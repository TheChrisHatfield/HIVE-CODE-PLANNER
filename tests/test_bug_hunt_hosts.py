"""bug-hunt R16: one hunt, several editors and agents."""

from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path

import pytest

from hive_planner import bug_hunt_continue as hook
from hive_planner import bug_hunt_hosts
from hive_planner.bug_hunt import (
    BugHuntError,
    install_bug_hunt,
    missing_bug_hunt_artifacts,
)
from hive_planner.bug_hunt_hosts import HOSTS, installed_hosts, parse_hosts


def _repo(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / "app.py").write_text("def f(x):\n    if x:\n        return 1\n", encoding="utf-8")
    return tmp_path


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _active(root: Path, **extra) -> None:
    state = {"active": True, "pause_seconds": 0, "ceiling": 50, "committed": 0, "consecutive_empty": 0}
    path = root / ".hive" / "bug-hunt" / "continue.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**state, **extra}), encoding="utf-8")


def _run(root: Path, monkeypatch, capsys, host: str, payload: dict) -> dict:
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    capsys.readouterr()
    assert hook.main(["--host", host]) == 0
    return json.loads(capsys.readouterr().out)


def test_parse_hosts() -> None:
    assert parse_hosts(None) == ()
    assert parse_hosts("claude, codex") == ("claude", "codex")
    assert parse_hosts(["all"]) == tuple(HOSTS)
    with pytest.raises(Exception, match="unknown host"):
        parse_hosts("emacs")


def test_every_host_installs_and_reports_complete(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = install_bug_hunt(root, hosts=["all"])
    assert result.hosts == tuple(HOSTS)
    assert installed_hosts(root) == tuple(HOSTS)
    assert missing_bug_hunt_artifacts(root) == []
    claude = _json(root / ".claude" / "settings.local.json")["hooks"]
    assert claude["Stop"][0]["hooks"][0]["args"][-2:] == ["--host", "claude"]
    assert _json(root / ".codex" / "hooks.json")["hooks"]["Stop"]
    assert _json(root / ".github" / "hooks" / "hive-bug-hunt.json")["hooks"]["agentStop"]
    again = install_bug_hunt(root)
    assert again.hosts == tuple(HOSTS)
    assert again.files_written == []


def test_one_host_leaves_cursor_out_and_keeps_other_hooks(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    settings = root / ".claude" / "settings.local.json"
    settings.parent.mkdir()
    mine = {"hooks": [{"type": "command", "command": "mine"}]}
    settings.write_text(json.dumps({"model": "x", "hooks": {"Stop": [mine]}}), encoding="utf-8")
    install_bug_hunt(root, hosts="claude")
    assert not (root / ".cursor").exists()
    assert missing_bug_hunt_artifacts(root) == []
    data = _json(settings)
    assert data["model"] == "x"
    assert data["hooks"]["Stop"][0] == mine and len(data["hooks"]["Stop"]) == 2
    install_bug_hunt(root, hosts="claude")
    assert len(_json(settings)["hooks"]["Stop"]) == 2


def test_a_broken_host_file_stops_the_install_before_writing(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    broken = root / ".codex" / "hooks.json"
    broken.parent.mkdir()
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(BugHuntError, match="not valid JSON"):
        install_bug_hunt(root, hosts="cursor,codex")
    assert not (root / ".hive").exists() and not (root / ".cursor").exists()


def test_a_persons_own_start_file_is_kept(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    own = root / ".claude" / "commands" / "bug-hunt.md"
    own.parent.mkdir(parents=True)
    own.write_text("mine\n", encoding="utf-8")
    install_bug_hunt(root, hosts="claude")
    assert own.read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("host", ["claude", "codex", "copilot"])
def test_stop_continues_in_the_hosts_words(tmp_path: Path, monkeypatch, capsys, host: str) -> None:
    root = _repo(tmp_path)
    install_bug_hunt(root, hosts=host, pause_seconds=0)
    _active(root)
    out = _run(root, monkeypatch, capsys, host, {"session_id": "a"})
    assert out["decision"] == "block"
    assert ".hive/bug-hunt/AGENT_PROMPT.md" in out["reason"]
    assert "app.py" in out["reason"]


def test_execute_reads_the_script_when_cursor_is_not_installed(tmp_path: Path) -> None:
    from hive_planner.launcher.cursor_chat_delivery import _command_missing, command_rel

    root = _repo(tmp_path)
    assert _command_missing(root, "bug hunt")
    install_bug_hunt(root, hosts="claude")
    assert not _command_missing(root, "bug hunt", by_path=True)
    assert _command_missing(root, "bug hunt")  # a Cursor chat would have nothing to go on
    assert command_rel(root, "bug hunt") == ".hive/bug-hunt/AGENT_PROMPT.md"
    install_bug_hunt(root, hosts="cursor")
    assert command_rel(root, "bug hunt") == ".cursor/commands/bug-hunt.md"


def test_cursor_keeps_its_followup_shape(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path)
    _active(root)
    out = _run(root, monkeypatch, capsys, "cursor", {"conversation_id": "a", "status": "completed"})
    assert "followup_message" in out


def test_another_chat_cannot_take_or_abort_the_hunt(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path)
    started = _run(root, monkeypatch, capsys, "claude", {"session_id": "a", "prompt": "bug hunt"})
    assert started["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    _active(root)
    assert _run(root, monkeypatch, capsys, "claude", {"session_id": "b"}) == {}
    assert _run(root, monkeypatch, capsys, "codex", {"session_id": "a"}) == {}
    assert _run(root, monkeypatch, capsys, "cursor", {"status": "aborted"}) == {}
    assert _json(root / ".hive" / "bug-hunt" / "continue.json")["active"] is True
    assert _run(root, monkeypatch, capsys, "claude", {"session_id": "a"})["decision"] == "block"


def test_a_finished_hunt_frees_the_next_chat(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path)
    _active(root, committed=50)
    assert _run(root, monkeypatch, capsys, "claude", {"session_id": "a"}) == {}
    assert not (root / ".hive" / "bug-hunt" / "owner.json").exists()


def test_the_continuation_message_is_not_a_new_hunt(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path)
    _active(root, committed=3)
    payload = {"session_id": "a", "prompt": hook.FOLLOWUP_MESSAGE}
    assert _run(root, monkeypatch, capsys, "codex", payload) == {}
    assert _json(root / ".hive" / "bug-hunt" / "continue.json")["committed"] == 3


def test_a_second_hook_leaves_a_waiting_pass_alone(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "other.py").write_text("def g(y):\n    if y:\n        return 2\n", encoding="utf-8")
    seen: list[dict] = []

    def sleep(_seconds) -> None:
        seen.append(hook.apply_continue(root, sleep=lambda _s: None))
        assert not (root / ".hive" / "bug-hunt" / "rank-rows.jsonl").exists()

    _active(root, pause_seconds=1, file="app.py", outcome="empty", scenario="none")
    assert hook.apply_continue(root, sleep=sleep).get("followup_message")
    assert seen == [{}]


def test_cursor_running_claudes_entry_is_left_to_cursors(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path)
    install_bug_hunt(root, hosts="cursor,claude", pause_seconds=0)
    _active(root)
    assert _run(root, monkeypatch, capsys, "claude", {"cursor_version": "3"}) == {}
    assert _json(root / ".hive" / "bug-hunt" / "continue.json")["active"] is True


def test_manual_host_runs_the_loop_without_a_hook(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path)
    install_bug_hunt(root, hosts="manual", pause_seconds=0)
    monkeypatch.chdir(root)
    assert hook.main(["--host", "manual", "--start"]) == 0
    assert (root / ".hive" / "bug-hunt" / "rank-pass.json").is_file()
    _active(root, file="app.py", outcome="skipped", scenario="x")
    capsys.readouterr()
    assert hook.main(["--host", "manual"]) == 0
    assert "do one iteration" in capsys.readouterr().out
    assert hook.main(["--host", "manual"]) == 0
    assert "has ended" in capsys.readouterr().out


def test_a_persons_hooks_survive_the_install(tmp_path):
    settings = tmp_path / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True)
    ours = {"type": "command", "command": "py .hive\\bug-hunt\\bug_hunt_continue.py --host claude"}
    mine = {"type": "command", "command": "MY-HOOK"}
    same_name = {"hooks": [{"type": "command", "command": "py tools/bug_hunt_continue.py"}]}
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [ours, mine]}, same_name]}}), encoding="utf-8")

    bug_hunt_hosts.register_hooks(tmp_path, "claude", 60)

    stop = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["Stop"]
    assert stop[:2] == [{"hooks": [mine]}, same_name]
    assert len(stop) == 3
    assert not bug_hunt_hosts.register_hooks(tmp_path, "claude", 60)


@pytest.mark.parametrize("hooks", [[{"keep": "me"}], {"Stop": {"command": "MY-HOOK"}}])
def test_an_unexpected_hook_shape_is_left_alone(tmp_path, hooks):
    settings = tmp_path / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True)
    before = json.dumps({"hooks": hooks})
    settings.write_text(before, encoding="utf-8")

    with pytest.raises(bug_hunt_hosts.HostError):
        bug_hunt_hosts.register_hooks(tmp_path, "claude", 60)

    assert settings.read_text(encoding="utf-8") == before


def test_the_manual_host_leaves_a_waiting_or_owned_hunt_alone(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    monkeypatch.chdir(root)
    token = root / hook.CONTINUE_REL
    token.parent.mkdir(parents=True)
    waiting = json.dumps({"active": False, "resume_pid": os.getpid(), "resume_deadline": time.time() + 600})
    token.write_text(waiting, encoding="utf-8")

    for argv in (["--host", "manual"], ["--host", "manual", "--start"]):
        assert hook.main(argv) == 0
        assert token.read_text(encoding="utf-8") == waiting

    _active(root)
    hook._claim(root, "cursor", "chat-A")
    before = token.read_text(encoding="utf-8")
    assert hook.main(["--host", "manual"]) == 0
    assert token.read_text(encoding="utf-8") == before
    assert _json(root / hook.OWNER_REL)["session"] == "chat-A"
    assert "Another chat" in capsys.readouterr().out


def test_hook_input_is_read_as_utf8_whatever_the_console_uses(monkeypatch):
    sent = '\ufeff{"session_id": "s", "last_assistant_message": "\u201cdone\u201d \u2705"}'
    stdin = io.TextIOWrapper(io.BytesIO(sent.encode("utf-8")), encoding="cp1252", errors="strict")
    monkeypatch.setattr("sys.stdin", stdin)

    assert json.loads(hook._read_payload_text())["last_assistant_message"] == "\u201cdone\u201d \u2705"


def test_the_shared_copy_finds_its_project_from_any_folder(tmp_path, monkeypatch):
    copy = tmp_path / "project" / ".hive" / "bug-hunt" / "bug_hunt_continue.py"
    nested = tmp_path / "project" / "vendored"
    (nested / ".git").mkdir(parents=True)
    monkeypatch.chdir(nested)
    monkeypatch.setattr(hook, "__file__", str(copy))

    assert hook.find_hunt_root() == (tmp_path / "project").resolve()


def test_adding_a_host_refreshes_the_ones_already_there(tmp_path):
    root = _repo(tmp_path)
    install_bug_hunt(root, pause_seconds=5)

    result = install_bug_hunt(root, hosts=["claude"], pause_seconds=9)

    assert result.hosts == ("cursor", "claude")
    command = (root / ".cursor" / "commands" / "bug-hunt.md").read_text(encoding="utf-8")
    assert "This run's pause is 9 seconds" in command

