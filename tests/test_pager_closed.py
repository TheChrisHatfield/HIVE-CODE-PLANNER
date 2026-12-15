"""pager_system R137: a page to a closed chat runs it in the background."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hive_planner import (
    pager,
    pager_closed,
    pager_listen,
    pager_onboard,
    pager_prune,
    pager_sessions,
)

SESSION = "11111111-2222-3333-4444-555555555555"


def _config(root: Path, *, wake: bool | None = True, extra: str = "") -> None:
    table = "" if wake is None else f"[closed_chats]\nwake = {'true' if wake else 'false'}\n\n"
    (root / pager.CONFIG_NAME).write_text(f'{table}[slots.scout]\nsession = "{SESSION}"\n{extra}', encoding="utf-8")


@pytest.fixture
def closed(tmp_path: Path, monkeypatch):
    """A project whose slot holds a saved chat with no window open; `turns` records the background runs."""
    root = tmp_path / "project"
    root.mkdir()
    projects = tmp_path / "claude-projects"
    (projects / "p").mkdir(parents=True)
    (projects / "p" / f"{SESSION}.jsonl").write_text(json.dumps({"cwd": str(root)}) + "\n", encoding="utf-8")
    monkeypatch.setattr(pager_prune, "_projects_dir", lambda: projects)
    monkeypatch.setattr(pager, "_claude_sessions_dir", lambda: tmp_path / "no-live-chats")
    monkeypatch.setenv("HIVE_CLAUDE", "claude-for-tests")
    monkeypatch.setenv("HIVE_PAGER_CMD", "hive-pager-for-tests")  # nothing is run to find a Python
    spawned: list[list[str]] = []
    monkeypatch.setattr(pager_closed.subprocess, "Popen", lambda argv, **kw: spawned.append(argv))
    _config(root)
    return root, spawned


def _page(root: Path, body: str = "hello") -> None:
    pager.page(root, "scout", "operator", body)


def _runs(monkeypatch, during=None, takes: bool = True, code: int = 0, one: bool = False) -> list[list[str]]:
    seen: list[list[str]] = []

    def run(argv, **kw):
        seen.append(argv)
        assert kw["env"][pager_closed.HEADLESS_ENV] == "1" and "CLAUDE_CODE_SESSION_ID" not in kw["env"]
        assert "wait scout" in kw["input"].decode("utf-8")
        root = Path(kw["cwd"])
        if takes:  # what `wait --one` does: the cursor moves past the oldest unread page
            records, _ = pager.read_slot(pager.slot_mailbox(root, "scout"))
            unread = [r["seq"] for r in records if r["seq"] > pager.read_cursor(root, "scout")]
            if unread:
                pager._state_file(root, "scout", "cursor").write_text(str(min(unread) if one else max(unread)), encoding="utf-8")
        if during:
            during()
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(pager_closed.subprocess, "run", run)
    return seen


def test_a_page_to_a_closed_chat_starts_the_runner(closed) -> None:
    root, spawned = closed
    _page(root)
    assert len(spawned) == 1 and spawned[0][-4:] == ["--root", str(root), "wake-closed", "scout"]


@pytest.mark.parametrize("wake", [False, None])
def test_nothing_starts_unless_the_project_asks(closed, wake) -> None:
    root, spawned = closed
    _config(root, wake=wake)
    _page(root)
    assert spawned == [] and pager_closed.run(root, "scout") == 0


def test_an_open_window_a_listener_or_a_missing_chat_is_not_run(closed, monkeypatch) -> None:
    root, spawned = closed
    monkeypatch.setattr(pager, "session_live", lambda session, *a: True)
    _page(root)
    monkeypatch.setattr(pager, "session_live", lambda session, *a: False)
    monkeypatch.setattr(pager_listen, "listener_live", lambda *a: True)
    _page(root)
    monkeypatch.setattr(pager_listen, "listener_live", lambda *a: False)
    monkeypatch.setattr(pager_prune, "transcript_exists", lambda *a: False)
    _page(root)
    assert spawned == []


def test_each_page_is_tried_once(closed, monkeypatch) -> None:
    root, _ = closed
    seen = _runs(monkeypatch)
    _page(root)
    assert pager_closed.run(root, "scout") == 1
    assert pager_closed.run(root, "scout") == 0 and len(seen) == 1  # still unread: not run again for it
    _page(root, "again")
    assert pager_closed.run(root, "scout") == 1 and len(seen) == 2
    argv = seen[0]
    assert argv[:4] == ["claude-for-tests", "-p", "--resume", SESSION]
    allowed = argv[argv.index("--allowedTools") + 1:]
    assert any(" wait scout:*)" in rule for rule in allowed) and all(rule.endswith(":*)") for rule in allowed)
    assert not any(word in rule for rule in allowed for word in (" slot ", " cluster ", " join", " nest "))


def test_a_page_that_arrives_during_a_turn_gets_its_own_turn(closed, monkeypatch) -> None:
    root, _ = closed
    later = iter(["two"])
    seen = _runs(monkeypatch, during=lambda: [_page(root, body) for body in [next(later, None)] if body])
    _page(root, "one")
    assert pager_closed.run(root, "scout") == 2 and len(seen) == 2


def test_only_one_runner_per_slot_and_a_dead_ones_lock_is_taken_over(closed, monkeypatch) -> None:
    root, _ = closed
    seen = _runs(monkeypatch)
    _page(root)
    lock = pager.store_paths(root)["store"] / "closed-wake-scout.lock"
    lock.write_text(str(os.getpid()), encoding="utf-8")
    assert pager_closed.run(root, "scout") == 0 and seen == []
    monkeypatch.setattr(pager_closed, "pid_alive", lambda pid: False)
    assert pager_closed.run(root, "scout") == 1 and not lock.exists()


def test_a_run_that_fails_is_logged_and_frees_the_slot(closed, monkeypatch) -> None:
    root, _ = closed

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(pager_closed.subprocess, "run", boom)
    _page(root)
    assert pager_closed.run(root, "scout") == 1
    store = pager.store_paths(root)["store"]
    assert not (store / "closed-wake-scout.lock").exists()
    assert "closed_wake_failed" in (store / "pager.log").read_text(encoding="utf-8")


def test_a_spawn_that_fails_never_fails_the_page(closed, monkeypatch) -> None:
    root, _ = closed

    def refuse(*a, **kw):
        raise OSError("no")

    monkeypatch.setattr(pager_closed.subprocess, "Popen", refuse)
    _page(root)
    records, _ = pager.read_slot(pager.slot_mailbox(root, "scout"))
    assert len(records) == 1


def test_a_wakeable_chat_is_not_reported_as_not_awake(closed) -> None:
    root, _ = closed
    assert pager_sessions.not_awake(root, pager.load_config(root), "scout", rows=[]) is None
    _config(root, wake=False)
    assert pager_sessions.not_awake(root, pager.load_config(root), "scout", rows=[]) == "closed"


def test_the_woken_chats_stop_hook_starts_no_listener(closed, monkeypatch) -> None:
    import io

    root, _ = closed
    monkeypatch.setenv(pager_closed.HEADLESS_ENV, "1")
    assert pager_listen.listen(root, "scout", SESSION, seconds=30, out=io.StringIO()) == 0
    assert not (pager.store_paths(root)["store"] / "listen-scout.beat").exists()


def test_the_settings_switch_is_written_and_kept(closed) -> None:
    root, _ = closed
    _config(root, wake=None)
    assert pager.load_config(root)["closed_chats"]["wake"] is False
    save = {"self_join": "request", "prune_auto": "safe", "nest_enabled": False, "nest_name": None}
    pager_onboard.save_settings(root, closed_wake=True, **save)
    assert pager.load_config(root)["closed_chats"]["wake"] is True
    pager_onboard.save_settings(root, **save)  # not said: kept
    assert pager.load_config(root)["closed_chats"]["wake"] is True


def test_a_packaged_hive_hands_the_runner_to_a_python_and_shares_no_library_folder(closed, monkeypatch) -> None:
    root, _ = closed
    seen: list[dict] = []
    monkeypatch.setattr(pager_closed.subprocess, "Popen", lambda argv, **kw: seen.append({"argv": argv, **kw}))
    monkeypatch.setattr(pager_onboard, "_candidates", lambda: [["python-for-tests"]])
    monkeypatch.setattr(pager_onboard, "_runs_pager_python", lambda cmd: True)
    monkeypatch.setattr(pager_closed.sys, "frozen", True, raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(pager_onboard, "scripts_dir", lambda: Path(__file__).resolve().parents[1] / "scripts")
    _page(root)
    assert seen[0]["argv"][0] == "python-for-tests" and seen[0]["argv"][1].endswith("hive_pager.py")
    assert "PYTHONPATH" not in seen[0]["env"]


def test_a_script_wrapper_on_path_gives_way_to_the_real_program(tmp_path: Path, monkeypatch) -> None:
    name = "claude.exe" if sys.platform == "win32" else "claude"
    real = tmp_path / ".vscode" / "extensions" / "anthropic.claude-code-9" / "resources" / "native-binary" / name
    real.parent.mkdir(parents=True)
    real.write_bytes(b"")
    monkeypatch.delenv("HIVE_CLAUDE", raising=False)
    monkeypatch.setattr(pager_closed.Path, "home", classmethod(lambda cls: tmp_path))
    other = tmp_path / "claude"
    other.write_bytes(b"")
    for found, expected in (("claude.cmd", str(real)), (str(other), str(other)), (None, str(real))):
        monkeypatch.setattr(pager_closed, "_binary", {})
        monkeypatch.setattr(pager_closed.shutil, "which", lambda _n, found=found: found)
        assert pager_closed.claude_binary() == expected


def test_the_card_shows_a_wakeable_closed_chat_green(closed) -> None:
    from hive_planner.launcher import pager_panel as pp

    root, _ = closed
    snap = pp.snapshot(root)
    agent = next(a for a in snap["agents"] if a["slot"] == "scout")
    assert agent["active"] and agent["closed"]
    assert pp.member_note(snap, "scout").endswith("window closed, wakes when messaged")
    _config(root, wake=False)
    agent = next(a for a in pp.snapshot(root)["agents"] if a["slot"] == "scout")
    assert not agent["active"] and not agent["closed"]


def test_a_slot_removed_and_joined_again_is_woken_for_its_new_pages(closed, monkeypatch) -> None:
    root, _ = closed
    seen = _runs(monkeypatch)
    for body in ("one", "two", "three"):
        _page(root, body)
    assert pager_closed.run(root, "scout") == 1
    pager_onboard.remove_slot(root, "scout", operator_confirm=True, force=True)
    assert not list(pager.store_paths(root)["store"].glob("closed-wake-scout.*"))  # cleared with the slot
    _config(root)
    pager._write_small(pager.store_paths(root)["store"] / "closed-wake-scout.json",
                       json.dumps({"seq": 3, "id": "a-page-long-gone"}))  # even a note that was left behind
    _page(root, "after")
    assert pager_closed.run(root, "scout") == 1 and len(seen) == 2


def test_a_lock_being_written_holds_and_one_older_than_any_run_does_not(closed, monkeypatch) -> None:
    root, _ = closed
    seen = _runs(monkeypatch)
    _page(root)
    lock = pager.store_paths(root)["store"] / "closed-wake-scout.lock"
    lock.write_text("", encoding="utf-8")  # created, number not yet in it
    assert pager_closed.run(root, "scout") == 0 and seen == []
    lock.write_text(str(os.getpid()), encoding="utf-8")  # a live number, but from before any run could still go
    os.utime(lock, (time.time() - 86400,) * 2)
    assert pager_closed.run(root, "scout") == 1


def test_a_program_that_has_gone_is_looked_for_again(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("HIVE_CLAUDE", raising=False)
    monkeypatch.setattr(pager_closed.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(pager_closed, "_binary", {})
    old, new = tmp_path / "old-claude", tmp_path / "new-claude"
    old.write_bytes(b"")
    here = [str(old)]
    monkeypatch.setattr(pager_closed.shutil, "which", lambda _n: here[0])
    assert pager_closed.claude_binary() == str(old)
    old.unlink()
    new.write_bytes(b"")
    here[0] = str(new)
    assert pager_closed.claude_binary() == str(new)
    new.unlink()
    here[0] = None
    assert pager_closed.claude_binary() is None
    new.write_bytes(b"")
    here[0] = str(new)
    assert pager_closed.claude_binary() is None  # found none: not searched again on every card refresh
    monkeypatch.setattr(pager_closed, "_LOOK_AGAIN_S", 0)
    assert pager_closed.claude_binary() == str(new)


@pytest.mark.parametrize(("takes", "code"), [(False, 0), (True, 1)])
def test_a_run_that_did_not_work_says_so_until_one_does(closed, monkeypatch, takes, code) -> None:
    from hive_planner.launcher import pager_panel as pp

    root, _ = closed
    _runs(monkeypatch, takes=takes, code=code)
    _page(root)
    assert pager_closed.run(root, "scout") == 1
    config = pager.load_config(root)
    assert pager_closed.last_failed(root, "scout")
    assert pager_sessions.not_awake(root, config, "scout", rows=[]) == "closed"
    snap = pp.snapshot(root)
    agent = next(a for a in snap["agents"] if a["slot"] == "scout")
    assert not agent["active"] and "the last wake failed" in pp.member_note(snap, "scout")
    _runs(monkeypatch)  # signed in again: the next page works and clears it
    _page(root, "again")
    assert pager_closed.run(root, "scout") == 1 and not pager_closed.last_failed(root, "scout")
    assert pager_sessions.not_awake(root, config, "scout", rows=[]) is None


def test_an_error_inside_the_hidden_runner_is_logged(closed) -> None:
    root, _ = closed
    (root / pager.CONFIG_NAME).write_text("[slots\n", encoding="utf-8")
    assert pager_closed.run(root, "scout") == 0
    store = pager.store_paths(root)["store"]
    assert "closed_wake_failed" in (store / "pager.log").read_text(encoding="utf-8")
    assert not (store / "closed-wake-scout.lock").exists()


@pytest.mark.parametrize("extra", [["--operator-confirm"], ["--trust", "human", "--operator-confirm"],
                                   ["--trust", "system"]])
def test_a_woken_chat_cannot_claim_the_users_yes(closed, monkeypatch, capsys, extra) -> None:
    from hive_planner import mcp_server

    root, _ = closed
    monkeypatch.setenv(pager_closed.HEADLESS_ENV, "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    argv = ["--root", str(root), "page", "operator", "--from", "scout", "--body", "x"]
    assert pager.main(argv + extra) != 0 and "no window open" in capsys.readouterr().err
    assert pager.main(argv) == 0  # without the claim it sends as usual
    flags = {"operator_confirm": True} if "--operator-confirm" in extra else {}
    if "--trust" in extra:
        flags["trust"] = extra[1]
    refused = mcp_server._pager_call({"root": str(root), **flags}, lambda r: {"ran": True})
    assert "no window open" in str(refused) and "ran" not in refused


def test_a_woken_chat_names_no_folder_so_any_folder_name_works(closed, monkeypatch, tmp_path):
    rules = pager_closed.allowed_tools("scout")
    assert "Bash(hive-pager-for-tests wait scout:*)" in rules
    assert not any("--root" in rule for rule in rules)
    root = tmp_path / "Files (x86)"
    root.mkdir()
    (root / pager.CONFIG_NAME).write_text("[slots.scout]\n", encoding="utf-8")
    assert "--root" in pager.command_for(root)  # an ordinary chat is still told the folder
    env = pager_closed.child_env(root, "scout", "s-1")
    for key in (pager_closed.HEADLESS_ENV, "HIVE_PAGER_ROOT"):
        monkeypatch.setenv(key, env[key])
    assert pager.command_for(root) == "hive-pager-for-tests"  # the card a woken chat is shown
    monkeypatch.chdir(tmp_path)  # outside the project: the folder comes from the environment
    assert pager.main(["read", "scout"]) == 0


def test_a_woken_chat_is_bound_to_its_own_slot_not_the_senders(closed, monkeypatch, tmp_path):
    monkeypatch.setenv("HIVE_PAGER_SLOT", "relay")  # set in the chat that sent the page
    monkeypatch.setenv("HIVE_PAGER_SESSION", "the-senders-session")
    monkeypatch.setenv("HIVE_PAGER_RUNTIME", "codex")
    env = pager_closed.child_env(tmp_path, "scout", "the-woken-session")
    assert (env["HIVE_PAGER_SLOT"], env["HIVE_PAGER_SESSION"]) == ("scout", "the-woken-session")
    assert "HIVE_PAGER_RUNTIME" not in env


def test_a_packaged_hive_looks_for_python_once(closed, monkeypatch, tmp_path):
    looks: list[list[str]] = []
    monkeypatch.setattr(pager_closed, "_python", [])
    monkeypatch.setattr(pager_closed.sys, "frozen", True, raising=False)
    monkeypatch.setattr(pager_closed.pager_onboard, "_candidates", lambda: [["py", "-3.11"]])
    monkeypatch.setattr(pager_closed.pager_onboard, "_runs_pager_python", lambda cmd: looks.append(cmd) or True)
    monkeypatch.setattr(pager_closed.pager_onboard, "scripts_dir", lambda: tmp_path)
    (tmp_path / pager_closed.pager_onboard.PAGER_SCRIPT).write_text("", encoding="utf-8")
    first = pager_closed._runner_argv(tmp_path, "scout")
    assert pager_closed._runner_argv(tmp_path, "scout") == first
    assert first[:2] == ["py", "-3.11"] and len(looks) == 1


@pytest.mark.parametrize("written", ['"yes"', "1", "0"])
def test_a_wake_setting_that_is_not_true_or_false_is_refused(tmp_path, written):
    (tmp_path / pager.CONFIG_NAME).write_text(f"[closed_chats]\nwake = {written}\n", encoding="utf-8")
    with pytest.raises(pager.PagerError, match="closed_chats.wake must be one of true, false"):
        pager.load_config(tmp_path)


def test_a_failed_wake_is_forgotten_once_the_page_is_read(closed):
    closed, _ = closed
    pager.page(closed, "scout", "operator", "hello")
    pager_closed._note_tried(closed, "scout", pager._newest_unread_seq(closed, "scout"), failed=True)
    assert pager_closed.last_failed(closed, "scout")
    pager._take(closed, "scout", 5, one=True)  # the user reopens the chat, which reads it
    assert not pager_closed.last_failed(closed, "scout")


def test_a_page_the_turn_left_unread_gets_another_turn(closed, monkeypatch):
    root, _ = closed
    pager.page(root, "scout", "operator", "one")
    pager.page(root, "scout", "operator", "two")
    _runs(monkeypatch, one=True)  # each turn takes the oldest page only, as a chat that stops after one would
    assert pager_closed.run(root, "scout") == 2
    assert pager._newest_unread_seq(root, "scout") <= pager.read_cursor(root, "scout")
