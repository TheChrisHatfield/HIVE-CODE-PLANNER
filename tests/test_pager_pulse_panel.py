"""hive-pager R146: the launcher's `Orchestrator ping` block and the timer thread behind it."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from hive_planner import pager, pager_clusters
from hive_planner import pager_pulse as pulse
from hive_planner.launcher import pager_panel, pager_panel_pulse

CONFIG = """
[slots.lead]
session = "sess-lead"

[slots.other]
session = "sess-other"
"""


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    for name in ("CLAUDE_CODE_SESSION_ID", "HIVE_PAGER_SESSION", "HIVE_PAGER_SLOT"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / pager.CONFIG_NAME).write_text(CONFIG, encoding="utf-8")
    pager_clusters.create(tmp_path, "dev", members=["lead", "other"])
    pager_clusters.create(tmp_path, "bare", members=["other"])
    pager_clusters.configure(tmp_path, "dev", gateway="lead")
    return tmp_path


def _until(check, seconds: float = 10.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def _open(root: Path, slot: str = "lead") -> list[str]:
    return sorted(r["task"] for task in (pulse.TASK, pulse.SETUP) for r in pulse.open_pages(root, slot, task))


def test_the_picker_offers_clusters_through_their_gateway_and_agents_but_not_reserved_slots():
    snap = {"clusters": [{"name": "dev", "gateway": "lead"}, {"name": "bare", "gateway": None}],
            "agents": [{"slot": "lead"}, {"slot": "operator"}, {"slot": "archive"}]}
    assert pager_panel_pulse.choices_from(snap) == {
        "dev  (cluster, gateway lead)": (None, "dev"),
        "bare  (cluster, no gateway yet)": (None, "bare"),
        "lead  (agent)": ("lead", None),
    }


def test_the_runner_sends_the_setup_page_then_stops_and_withdraws(root):
    runner = pulse.Runner()
    assert runner.start(root, cluster="dev", every=300) == "lead"
    assert _until(lambda: _open(root) == [pulse.SETUP])
    assert runner.running and any("setup page sent to lead" in line for line in runner.lines())
    runner.stop(wait=True)
    assert not runner.running and _open(root) == []
    assert any("stopped; nothing left open" in line for line in runner.lines())


def test_the_runner_refuses_what_the_timer_could_not_do(root, monkeypatch):
    runner = pulse.Runner()
    with pytest.raises(pager.PagerError, match="gateway"):
        runner.start(root, cluster="bare", every=300)
    with pytest.raises(pager.PagerError, match="interval"):
        runner.start(root, cluster="dev", every=30)
    with pytest.raises(pager.PagerError, match="not an agent"):
        runner.start(root, to="operator", every=300)
    monkeypatch.setenv("HIVE_PAGER_SLOT", "other")
    with pytest.raises(pager.PagerError, match="HIVE_PAGER_SLOT"):
        runner.start(root, cluster="dev", every=300)
    assert not runner.running and _open(root) == []


def test_a_second_start_is_refused_while_running(root):
    runner = pulse.Runner()
    runner.start(root, to="lead", every=300)
    try:
        with pytest.raises(pager.PagerError, match="already running"):
            runner.start(root, to="lead", every=300)
    finally:
        runner.stop(wait=True)


def test_the_runner_can_start_again_after_a_stop(root):
    runner = pulse.Runner()
    for _ in range(2):
        runner.start(root, to="lead", every=300)
        assert _until(lambda: _open(root) == [pulse.SETUP])
        runner.stop(wait=True)
        assert _open(root) == []


def test_an_unexpected_error_on_the_thread_is_shown_not_lost(root, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(pulse, "run", boom)
    runner = pulse.Runner()
    runner.start(root, to="lead", every=300)
    assert _until(lambda: not runner.running)
    assert any("stopped by an error: boom" in line for line in runner.lines())


def test_the_last_choice_is_kept_in_the_store(root):
    pulse.save_choice(root, {"to": None, "cluster": "dev", "every": "30m"})
    assert pulse.load_choice(root) == {"to": None, "cluster": "dev", "every": "30m"}
    (pager.store_paths(root)["store"] / pulse.CHOICE_FILE).write_text("[1]", encoding="utf-8")
    assert pulse.load_choice(root) == {}


@pytest.fixture
def block(root: Path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    app.withdraw()
    said: list[str] = []
    monkeypatch.setattr(pager_panel_pulse.messagebox, "showwarning", lambda title, text: said.append(text))
    monkeypatch.setattr(pager_panel_pulse.messagebox, "askyesno", lambda *a, **k: True)
    panel = pager_panel.PagerPanel(lambda: root)
    body = tk.Frame(app)
    panel.pulse = pager_panel_pulse.PulseSection(panel, body)
    monkeypatch.setattr(panel, "refresh", lambda force=False: None)
    snap = pager_panel.snapshot(root)
    panel.snap = snap
    panel.pulse.load(snap)
    yield panel, root, said
    panel.pulse_runner.stop(wait=True)
    app.destroy()


def test_start_and_stop_buttons_run_and_end_the_ping(block):
    panel, root, said = block
    section = panel.pulse
    section.target.set("dev  (cluster, gateway lead)")
    section.every.set("5m")
    section.on_start()
    assert said == [] and panel.pulse_runner.running
    assert _until(lambda: _open(root) == [pulse.SETUP])
    assert pulse.load_choice(root) == {"to": None, "cluster": "dev", "every": "5m"}
    section.on_stop()
    assert _until(lambda: not panel.pulse_runner.running) and _open(root) == []
    section._sync()
    assert section.status.get().startswith("Stopped.")


def test_start_says_what_is_missing(block):
    panel, _root, said = block
    panel.pulse.on_start()
    assert said == ["Pick the orchestrator first."]
    panel.pulse.target.set("bare  (cluster, no gateway yet)")
    panel.pulse.on_start()
    assert "gateway" in said[-1] and not panel.pulse_runner.running
    panel.pulse.target.set("lead  (agent)")
    panel.pulse.every.set("soon")
    panel.pulse.on_start()
    assert "not an interval" in said[-1] and not panel.pulse_runner.running


def test_declining_the_question_starts_nothing(block, monkeypatch):
    panel, root, said = block
    monkeypatch.setattr(pager_panel_pulse.messagebox, "askyesno", lambda *a, **k: False)
    panel.pulse.target.set("lead  (agent)")
    panel.pulse.on_start()
    assert said == [] and not panel.pulse_runner.running and _open(root) == []


def test_the_last_choice_comes_back_when_the_block_is_built_again(block):
    panel, root, _said = block
    pulse.save_choice(root, {"to": "lead", "cluster": None, "every": "45m"})
    section = pager_panel_pulse.PulseSection(panel, panel.pulse.note.master)
    section.load(panel.snap)
    assert section.target.get() == "lead  (agent)" and section.every.get() == "45m"


def test_another_project_resets_the_pick_but_not_a_running_ping(block):
    panel, _root, _said = block
    panel.pulse.target.set("lead  (agent)")
    panel.pulse.every.set("1h")
    panel.pulse.reset()
    assert panel.pulse.target.get() == "" and panel.pulse.every.get() == pager_panel_pulse.DEFAULT_EVERY
