"""R137: wake a closed chat. A page to a slot whose chat has no window open starts one background Claude Code
turn on that chat's own transcript (`claude -p --resume`), which takes the page, answers it and ends.

Off unless the project sets `[closed_chats] wake = true`: it spends tokens with nobody watching. The turn runs
under the project's own permission settings, plus leave to run the pager's read, reply and ack commands, without
which it could not answer. One run per slot at a time; each new page is tried once.

R145: the person may give these runs full control, which skips every permission question. The choice is kept in
their own registry (elsewhere, their home), never in the project: a cloned repository must not be able to grant it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from hive_planner import pager, pager_listen, pager_onboard, pager_prune
from hive_planner.hidden_process import hidden_process_kwargs
from hive_planner.pid_check import pid_alive

HEADLESS_ENV = "HIVE_PAGER_HEADLESS"  # set on the woken chat: its Stop hook starts no listener
TURN_LIMIT_S = 900
_ROUNDS = 5  # pages that arrive during a turn are taken in further turns, this many at most
_LOCK_WRITE_S = 10  # a lock with no number in it this fresh is one being written
_LOCK_DEAD_S = _ROUNDS * TURN_LIMIT_S + 60  # no runner lives longer, whatever process now has its number
# What the chat that happens to send the page leaves in the environment. A woken chat is its own session.
_SESSION_ENV = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_AGENT_SDK_VERSION")
_SESSION_ENV_PREFIXES = ("CLAUDE_CODE_SESSION", "CLAUDE_CODE_CHILD", "CLAUDE_CODE_ENTRYPOINT",
                         "CLAUDE_CODE_MESSAGING", "CLAUDE_CODE_SSE", "CLAUDE_CODE_EXECPATH")
_binary: dict[str, tuple[float, str | None]] = {}  # when it was looked for, what was found
_LOOK_AGAIN_S = 60
_python: list[str] = []  # the Python a packaged Hive found: finding it starts one, on the sender's own thread


def claude_binary() -> str | None:
    """The Claude Code program: `HIVE_CLAUDE`, the one on PATH, or the newest one an editor extension ships."""
    given = os.environ.get("HIVE_CLAUDE", "").strip()
    if given:
        return given
    looked, found = _binary.get("claude", (0.0, None))
    # an extension update removes the old version's folder, and a long-running launcher must follow it
    if not (os.path.isfile(found) if found else time.monotonic() - looked < _LOOK_AGAIN_S and looked):
        found = shutil.which("claude")
        if not found or Path(found).suffix.lower() in (".cmd", ".bat", ".ps1"):
            # a script wrapper would re-read the quoted permission rules; the real program takes them as given
            name = "claude.exe" if sys.platform == "win32" else "claude"
            shipped = [p for editor in (".vscode", ".vscode-insiders", ".cursor")
                       for p in (Path.home() / editor / "extensions").glob(
                           f"anthropic.claude-code-*/resources/native-binary/{name}")]
            found = str(max(shipped, key=lambda p: p.stat().st_mtime)) if shipped else found
        _binary["claude"] = (time.monotonic(), found)
    return found


_GRANTS_KEY = r"Software\HivePlanner\PagerFullAccess"  # one value a project, in the person's own registry hive


def _project_key(root: Path) -> str:
    return os.path.normcase(str(Path(root).resolve()))


def _grants_file() -> Path:
    """Not Windows: the account's own home, as the system records it, whatever `HOME` says."""
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".hive-planner" / "pager-full-access.json"


def full_access(root: Path) -> bool:
    """Whether the person gave this project full control. What cannot be read gives nothing.

    Kept where no environment variable can move it: the run is started by whoever sends the page, so a settings
    folder found through `APPDATA` or `HOME` could be one the sender made up. It is also the same place for a
    packaged Hive and for the Python that runs the wake."""
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _GRANTS_KEY) as key:
                return winreg.QueryValueEx(key, _project_key(root))[0] == 1
        data = json.loads(_grants_file().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(data, list) and _project_key(root) in data


def set_full_access(root: Path, allowed: bool) -> None:
    """Raises `OSError` when the change cannot be made, so a failed opt-out is never taken for done."""
    if allowed == full_access(root):
        return
    name = _project_key(root)
    if sys.platform == "win32":
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _GRANTS_KEY) as key:
            if allowed:
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 1)
            else:
                winreg.DeleteValue(key, name)
        return
    try:
        held = set(json.loads(_grants_file().read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, RecursionError):
        held = set()
    pager._write_small(_grants_file(), json.dumps(sorted(held | {name} if allowed else held - {name})))


def wakeable(root: Path, config: dict, slot: str) -> bool:
    """True when a page to this slot would wake its chat even with no window open."""
    if not config.get("closed_chats", {}).get("wake") or slot in pager.RESERVED:
        return False
    body = config["slots"].get(slot, {})
    session = body.get("session")
    if not session or body.get("wake") is not None or pager_onboard.is_other_ide(session):
        return False  # no chat, a slot the daemon drives (D14), or an agent no program of ours can start
    return claude_binary() is not None and pager_prune.transcript_exists(session)


def _window_open(root: Path, slot: str, session: str) -> bool:
    return pager.session_live(session) or pager_listen.listener_live(root, slot)


def _store_file(root: Path, slot: str, suffix: str) -> Path:
    return pager.store_paths(root)["store"] / f"closed-wake-{slot}.{suffix}"


def _note(root: Path, slot: str) -> dict:
    try:
        note = json.loads(_store_file(root, slot, "json").read_text(encoding="utf-8"))
        return note if isinstance(note, dict) else {}
    except (OSError, ValueError):
        return {}


def last_failed(root: Path, slot: str) -> bool:
    """True when the run for the newest tried page could not do its job, so a page there is still unheard."""
    note = _note(root, slot)
    if not note.get("failed") or _tried(root, slot) <= 0 or note.get("cursor") != pager.read_cursor(root, slot):
        return False  # nothing tried, or the mail has been read since (in a reopened window)
    return not _store_file(root, slot, "lock").exists()  # a run still going has not failed yet


def _tried(root: Path, slot: str) -> int:
    """The newest page already given a run. 0 when that page is not in this mailbox: a slot removed and joined
    again numbers its pages from 1, and an old note must not silence them."""
    note = _note(root, slot)
    try:
        seq, page = int(note["seq"]), note["id"]
    except (ValueError, KeyError, TypeError):
        return 0
    records, _ = pager.read_slot(pager.slot_mailbox(root, slot))
    return seq if any(r["id"] == page and r["seq"] == seq for r in records) else 0


def _note_tried(root: Path, slot: str, seq: int, failed: bool = False) -> None:
    records, _ = pager.read_slot(pager.slot_mailbox(root, slot))
    page = next((r["id"] for r in records if r["seq"] == seq), "")
    pager._write_small(_store_file(root, slot, "json"), json.dumps(
        {"seq": seq, "id": page, "failed": failed, "cursor": pager.read_cursor(root, slot)}))


def _due(root: Path, slot: str) -> str | None:
    """The session to wake now, or None: nothing new for the slot, its window is open, or it cannot be woken."""
    config = pager.load_config(root)
    if not wakeable(root, config, slot):
        return None
    session = config["slots"][slot]["session"]
    if pager._newest_unread_seq(root, slot) <= _tried(root, slot) or _window_open(root, slot, session):
        return None
    return session


def _runner_argv(root: Path, slot: str) -> list[str] | None:
    """The command that runs `wake-closed` in a process of its own. A packaged Hive cannot run the pager itself,
    so it uses a Python and the launcher script of its checkout, as the hooks do."""
    tail = ["--root", str(root), "wake-closed", slot]
    if not getattr(sys, "frozen", False):
        quiet = Path(sys.executable).with_name("pythonw.exe")
        return [str(quiet if quiet.is_file() else sys.executable), "-m", "hive_planner.pager", *tail]
    script = pager_onboard.scripts_dir() / pager_onboard.PAGER_SCRIPT
    if not _python:
        _python[:] = next((c for c in pager_onboard._candidates() if pager_onboard._runs_pager_python(c)), [])
    return [*_python, str(script), *tail] if _python and script.is_file() else None


def kick(root: Path, slot: str) -> bool:
    """A page was just written for `slot`: when its chat is closed, start the runner. Returns at once."""
    if _due(root, slot) is None:
        return False
    argv = _runner_argv(root, slot)
    if argv is None:
        _note_tried(root, slot, pager._newest_unread_seq(root, slot), failed=True)
        pager._log(root, "closed_wake_failed", slot=slot, error="no Python found to run the pager")
        return False
    env = dict(os.environ)
    if not getattr(sys, "frozen", False):  # a packaged Hive's own folder holds libraries built for it alone
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH")) if p)
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": env}
    flags = hidden_process_kwargs().get("creationflags", 0)
    # The sender is often a command inside another chat, whose tool ends its whole process tree: break away from
    # it where Windows allows, so the woken chat is not cut off when the sending command returns.
    for extra in ((0x01000000,) if sys.platform == "win32" else ()) + (0,):
        try:
            subprocess.Popen(argv, creationflags=flags | extra, **quiet)
            return True
        except OSError as exc:
            error = str(exc)
    _note_tried(root, slot, pager._newest_unread_seq(root, slot), failed=True)
    pager._log(root, "closed_wake_failed", slot=slot, error=error)
    return False


def _lock(root: Path, slot: str) -> bool:
    """One runner per slot. A lock left by a runner that was killed is taken over."""
    path = _store_file(root, slot, "lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            return True
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
                holder = path.read_text(encoding="utf-8").strip()
                held = pid_alive(int(holder)) if holder.isdecimal() else age < _LOCK_WRITE_S
                if held and age < _LOCK_DEAD_S:
                    return False
                path.unlink()
            except (OSError, ValueError):
                return False
    return False


def _chat_folder(session: str, root: Path) -> Path:
    """The folder the chat was started in (its transcript names it): a resume from elsewhere does not find it."""
    for path in pager_prune._projects_dir().glob(f"*/{session}.jsonl"):
        try:
            with open(path, encoding="utf-8") as fh:
                for _, line in zip(range(50), fh):
                    cwd = json.loads(line).get("cwd")
                    if isinstance(cwd, str) and Path(cwd).is_dir():
                        return Path(cwd)
        except (OSError, ValueError, AttributeError):
            continue
    return root


def allowed_tools(slot: str) -> list[str]:
    """The pager commands a woken chat needs to take a page and answer it, and no others. No folder is named:
    a rule cannot spell one with brackets in it."""
    cmd = pager.command_base()
    wanted = (f"wait {slot}", f"read {slot}", f"ack {slot}", "page")
    return [f"{tool}({cmd} {what}:*)" for tool in ("Bash", "PowerShell") for what in wanted]


def child_env(root: Path, slot: str, session: str) -> dict[str, str]:
    """The woken chat's environment: the sender's, less what names the sender, bound to its own slot (R56)."""
    env = {k: v for k, v in os.environ.items()
           if k not in _SESSION_ENV and not k.startswith(_SESSION_ENV_PREFIXES)}
    env.pop("HIVE_PAGER_RUNTIME", None)  # the sender may be an agent from another IDE
    env.update({HEADLESS_ENV: "1", "HIVE_PAGER_ROOT": str(root.resolve()),
                "HIVE_PAGER_SLOT": slot, "HIVE_PAGER_SESSION": session})
    return env


def _turn(root: Path, slot: str, session: str) -> bool:
    """One background turn. False when it ended without taking any page."""
    before = pager.read_cursor(root, slot)
    argv = [claude_binary(), "-p", "--resume", session, "--input-format", "stream-json", "--output-format",
            "stream-json", "--verbose", "--allowedTools", *allowed_tools(slot)]
    folder = _chat_folder(session, root)
    # read at each turn, so opting out takes effect with the next one. A chat that was started outside the project
    # runs there, and the person gave control of this project only
    full = full_access(root) and folder.resolve().is_relative_to(root.resolve())
    if full:
        argv += ["--permission-mode", "bypassPermissions"]
    line = json.dumps({"type": "user", "message": {"role": "user", "content": pager._wake_prompt(root, slot, pager.command_base())}})
    pager._log(root, "closed_wake", slot=slot, session=session, full_access=full)
    with open(_store_file(root, slot, "log"), "wb") as out:  # the last run only
        done = subprocess.run(argv, cwd=str(folder), env=child_env(root, slot, session),
                              input=(line + "\n").encode("utf-8"), stdout=out, stderr=subprocess.STDOUT,
                              timeout=TURN_LIMIT_S, check=False, **hidden_process_kwargs())
    if done.returncode or pager.read_cursor(root, slot) <= before:  # signed out, chat gone, or nothing read
        pager._log(root, "closed_wake_failed", slot=slot, error=f"exit {done.returncode}; no page taken. "
                   f"Its output is in {_store_file(root, slot, 'log').name}")
        return False
    pager._log(root, "closed_wake_done", slot=slot, exit=done.returncode)
    return True


def _log_failure(root: Path, slot: str, exc: Exception) -> None:
    pager._log(root, "closed_wake_failed", slot=slot, error=f"{type(exc).__name__}: {exc}"[:300])


def run(root: Path, slot: str) -> int:
    """Wake the slot's closed chat until it has been given every new page. Returns the number of turns run."""
    turns = 0
    while turns < _ROUNDS and _lock(root, slot):
        try:
            while turns < _ROUNDS and (session := _due(root, slot)):
                seq = pager._newest_unread_seq(root, slot)
                # noted before the turn: a run that fails must not be started again for the same page
                turns += 1
                _note_tried(root, slot, seq, failed=True)  # until the turn shows it worked
                worked = _turn(root, slot, session)
                # a turn that stopped with pages left is noted at what it read, so they get a turn of their own
                _note_tried(root, slot, min(seq, pager.read_cursor(root, slot)) if worked else seq, failed=not worked)
        except (pager.PagerError, OSError, subprocess.TimeoutExpired) as exc:
            _log_failure(root, slot, exc)  # this process has no console: the log is the only place to say it
            break
        finally:
            _store_file(root, slot, "lock").unlink(missing_ok=True)
        try:
            if not _due(root, slot):  # a page written while the lock was held kicked nobody: look once more
                break
        except (pager.PagerError, OSError) as exc:
            _log_failure(root, slot, exc)
            break
    return turns
