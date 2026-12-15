"""hive-pager R142: the interval ping to the orchestrator (hive_planner/pager_pulse.py)."""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
from pathlib import Path

import pytest

from hive_planner import pager
from hive_planner import pager_pulse as pulse

CONFIG = """
[slots.lead]
session = "sess-lead"

[slots.other]
session = "sess-other"

[clusters.dev]
members = ["lead", "other"]
mode = "all"
gateway = "lead"
silo = true
"""


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    for name in ("CLAUDE_CODE_SESSION_ID", "HIVE_PAGER_SESSION", "HIVE_PAGER_SLOT"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "hive-pager.toml").write_text(CONFIG, encoding="utf-8")
    return tmp_path


def _pings(root: Path) -> list[dict]:
    records, _ = pager.read_slot(pager.slot_mailbox(root, "lead"))
    return [r for r in pager.latest_states(records).values() if r.get("task") == pulse.TASK]


def test_interval_parsing():
    assert (pulse.seconds("150s"), pulse.seconds("5m"), pulse.seconds("2h"), pulse.seconds("120")) == (150, 300, 7200, 120)
    for bad in ("119s", "0", "25h", "soon", "5d", ""):
        with pytest.raises(argparse.ArgumentTypeError):
            pulse.seconds(bad)


def test_an_unread_ping_is_not_stacked_and_is_replaced_later(root):
    outcome, skipped = pulse.beat(root, "lead", 300, 0)
    assert outcome.startswith("sent") and skipped == 0
    for expect in range(1, pulse.RESEND_AFTER + 1):
        assert pulse.beat(root, "lead", 300, skipped)[1] == expect
        skipped = expect
    assert len(_pings(root)) == 1
    assert pulse.beat(root, "lead", 300, skipped)[0].startswith("sent")
    assert sorted(r["status"] for r in _pings(root)) == ["cancelled", "pending"]


def test_a_read_but_unacked_ping_is_cancelled_for_the_next(root):
    pulse.beat(root, "lead", 300, 0)
    taken = pager.wait(root, "lead", 1, one=True)
    assert taken[0]["body"] == "." and taken[0]["trust"] == "human"
    assert pulse.beat(root, "lead", 300, 0)[0].startswith("sent")
    assert sorted(r["status"] for r in _pings(root)) == ["cancelled", "pending"]


def test_an_acked_ping_is_left_alone(root):
    pulse.beat(root, "lead", 300, 0)
    taken = pager.wait(root, "lead", 1, one=True)
    pager.ack(root, "lead", taken[0]["seq"])
    pulse.beat(root, "lead", 300, 0)
    assert sorted(r["status"] for r in _pings(root)) == ["acked", "pending"]


def test_cluster_pings_its_gateway_even_when_sealed(root):
    assert pulse.target(root, None, "dev") == "lead"
    assert pulse.beat(root, "lead", 300, 0)[0].startswith("sent")


def test_cluster_without_a_gateway_says_how_to_set_one(root):
    (root / "hive-pager.toml").write_text(CONFIG.replace('gateway = "lead"\n', ""), encoding="utf-8")
    with pytest.raises(pager.PagerError, match="--gateway"):
        pulse.target(root, None, "dev")


def test_a_chat_may_not_send_pings_as_the_person(root, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-other")
    assert pulse.main(["--to", "lead", "--root", str(root), "--count", "1"]) == 1
    assert _pings(root) == []


def test_main_sends_setup_then_a_dot_per_interval(root, monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(pulse, "_pause", lambda _stop, seconds: waits.append(seconds))
    assert pulse.main(["--cluster", "dev", "--every", "2m", "--count", "2", "--root", str(root)]) == 0
    assert waits == [120, 120]
    records, _ = pager.read_slot(pager.slot_mailbox(root, "lead"))
    assert [r.get("task") for r in records] == ["pulse-setup", "orchestrate"]  # the second beat found it unread


def test_the_longest_interval_can_be_sent(root):
    assert pulse.beat(root, "lead", pulse.MAX_EVERY_S, 0)[0].startswith("sent")


def test_an_ack_that_lands_mid_beat_does_not_lose_the_beat(root, monkeypatch):
    pulse.beat(root, "lead", 300, 0)
    taken = pager.wait(root, "lead", 1, one=True)
    real = pager.cancel

    def ack_first(where, page_id):
        pager.ack(where, "lead", taken[0]["seq"])
        return real(where, page_id)

    monkeypatch.setattr(pager, "cancel", ack_first)
    assert pulse.beat(root, "lead", 300, 0)[0].startswith("sent")
    assert sorted(r["status"] for r in _pings(root)) == ["acked", "pending"]


def test_the_daemon_does_not_repage_before_the_replacement(root):
    pulse.beat(root, "lead", 300, 0)
    later = pager._now() + dt.timedelta(seconds=300 * (pulse.RESEND_AFTER + 1) + 30)
    assert pager.serve_once(root, later)["repaged"] == 0


def _open(root: Path, slot: str) -> list[str]:
    return sorted(r["task"] for task in (pulse.TASK, pulse.SETUP) for r in pulse.open_pages(root, slot, task))


def test_restarts_keep_one_setup_page(root, monkeypatch):
    monkeypatch.setattr(pulse, "_pause", lambda _stop, _s: False)
    for _ in range(3):
        assert pulse.main(["--to", "lead", "--count", "1", "--root", str(root)]) == 0
    assert _open(root, "lead") == [pulse.TASK, pulse.SETUP]


def test_a_new_gateway_and_ctrl_c_withdraw_the_open_pages(root, monkeypatch):
    waits: list[float] = []

    def step(_seconds):
        waits.append(_seconds)
        if len(waits) == 2:
            (root / "hive-pager.toml").write_text(
                CONFIG.replace('gateway = "lead"', 'gateway = "other"'), encoding="utf-8")
        if len(waits) == 3:
            assert _open(root, "lead") == [] and _open(root, "other") == [pulse.TASK, pulse.SETUP]
            raise KeyboardInterrupt

    monkeypatch.setattr(pulse, "_pause", lambda _stop, seconds: step(seconds))
    assert pulse.main(["--cluster", "dev", "--root", str(root)]) == 0
    assert len(waits) == 3 and _open(root, "other") == []


@pytest.mark.parametrize("name", ["operator", "archive", "dev"])
def test_only_an_agent_can_be_pinged(root, name):
    with pytest.raises(pager.PagerError):
        pulse.target(root, name, None)


def test_a_negative_count_is_refused(root):
    with pytest.raises(SystemExit):
        pulse.main(["--to", "lead", "--count", "-1", "--root", str(root)])


def test_printing_survives_a_narrow_console(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(pulse.sys, "stdout", out)
    pager._utf8_output()
    pulse.say("not sent: \u03a9")


def test_a_new_chat_in_the_slot_gets_the_setup_page(root, monkeypatch):
    def step(_seconds):
        for rec in pager.wait(root, "lead", 1):
            pager.ack(root, "lead", rec["seq"])
        (root / "hive-pager.toml").write_text(CONFIG.replace("sess-lead", "sess-new"), encoding="utf-8")

    monkeypatch.setattr(pulse, "_pause", lambda _stop, seconds: step(seconds))
    assert pulse.main(["--to", "lead", "--count", "1", "--root", str(root)]) == 0
    assert _open(root, "lead") == [pulse.TASK, pulse.SETUP]


def test_a_full_mailbox_at_start_does_not_end_the_timer(root, monkeypatch, capsys):
    (root / "hive-pager.toml").write_text(CONFIG + "[timing]\ndepth_limit = 1\n", encoding="utf-8")
    real = pager.page(root, "lead", "other", "work")

    def step(_seconds):
        taken = pager.wait(root, "lead", 1)
        pager.ack(root, "lead", taken[-1]["seq"])

    monkeypatch.setattr(pulse, "_pause", lambda _stop, seconds: step(seconds))
    assert real["status"] == "pending"
    assert pulse.main(["--to", "lead", "--count", "1", "--root", str(root)]) == 0
    assert "setup page not sent" in capsys.readouterr().out
    assert _open(root, "lead") == [pulse.SETUP]  # sent on the first beat; the dot waits for room


def test_a_ping_nobody_read_is_reported(root):
    skipped = 0
    for _ in range(pulse.RESEND_AFTER + 2):
        outcome, skipped = pulse.beat(root, "lead", 300, skipped)
        if outcome.startswith("sent") and "never read" in outcome:
            return
    pytest.fail("the replaced unread ping was not reported")


def test_stop_says_when_a_page_could_not_be_withdrawn(root, monkeypatch, capsys):
    def stop(_seconds):
        monkeypatch.setattr(pulse, "withdraw", lambda *_a: None)
        raise KeyboardInterrupt

    monkeypatch.setattr(pulse, "_pause", lambda _stop, seconds: stop(seconds))
    assert pulse.main(["--to", "lead", "--root", str(root)]) == 0
    assert "could not be withdrawn" in capsys.readouterr().out


def test_a_leftover_slot_variable_is_refused_plainly(root, monkeypatch, capsys):
    monkeypatch.setenv("HIVE_PAGER_SLOT", "other")
    assert pulse.main(["--to", "lead", "--count", "1", "--root", str(root)]) == 1
    assert "HIVE_PAGER_SLOT" in capsys.readouterr().err and _pings(root) == []


def test_an_unknown_slot_error_names_the_project_folder(root, capsys):
    assert pulse.main(["--to", "nobody", "--root", str(root)]) == 1
    assert str(root.resolve()) in capsys.readouterr().err


def test_a_ping_held_by_the_wake_limit_is_not_called_unread(root):
    (root / "hive-pager.toml").write_text(CONFIG + "[timing]\ndaily_wake_budget = 1\n", encoding="utf-8")
    skipped, sent = 0, []
    for _ in range(2 * pulse.RESEND_AFTER + 3):
        outcome, skipped = pulse.beat(root, "lead", 300, skipped)
        if outcome.startswith("sent"):
            sent.append(outcome)
    _, replaced_unread, replaced_held = sent
    assert "never read" in replaced_unread and "held by the wake limit" in replaced_unread  # the first did wake
    assert "held by the wake limit" in replaced_held and "never read" not in replaced_held


def test_a_chat_that_leaves_mid_run_is_warned_about_once(root, monkeypatch, capsys):
    def leave(_seconds):
        (root / "hive-pager.toml").write_text(CONFIG.replace('session = "sess-lead"\n', ""), encoding="utf-8")

    monkeypatch.setattr(pulse, "_pause", lambda _stop, seconds: leave(seconds))
    assert pulse.main(["--to", "lead", "--count", "3", "--root", str(root)]) == 0
    assert capsys.readouterr().out.count("nothing wakes lead") == 1


def test_a_hand_edited_mailbox_does_not_crash_the_timer(root, monkeypatch, capsys):
    record = {"v": 1, "seq": "x", "id": "z", "ts_utc": "nope", "from": "operator", "to": "lead", "kind": "page",
              "status": "pending", "thread": "z", "body": "", "task": pulse.TASK}

    def spoil(_seconds):
        with pager.slot_mailbox(root, "lead").open("ab") as handle:
            handle.write((json.dumps(record) + "\n").encode("utf-8"))

    monkeypatch.setattr(pulse, "_pause", lambda _stop, seconds: spoil(seconds))
    assert pulse.main(["--to", "lead", "--count", "1", "--root", str(root)]) == 0
    assert "not sent" in capsys.readouterr().out


def test_the_pause_ends_as_soon_as_the_stop_flag_is_set():
    import threading
    import time

    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    began = time.monotonic()
    assert pulse._pause(stop, 30) is True
    assert time.monotonic() - began < 3
    assert pulse._pause(threading.Event(), 0) is False


def test_a_number_too_long_to_read_is_refused_as_an_interval():
    with pytest.raises(pager.PagerError, match="not an interval"):
        pulse.parse_every("9" * 5000 + "m")
    with pytest.raises(argparse.ArgumentTypeError):
        pulse.seconds("9" * 5000)
