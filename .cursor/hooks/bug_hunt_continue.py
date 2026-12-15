"""Stop hook: wait the bug-hunt pause, then start the next inference pass.

Ranking imports hive_planner.bug_hunt. install_bug_hunt copies this file into the project:
`.cursor/hooks/` for Cursor, `.hive/bug-hunt/` for every other host (bug-hunt R16).
`--host` names who is calling: cursor (default), claude, codex, copilot, or manual.
A hook's stdout is always JSON, in that host's words. `--host manual` is run by the agent
itself where there is no hook, and prints plain text.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

CONTINUE_REL = Path(".hive") / "bug-hunt" / "continue.json"
RECOVERY_REL = Path(".hive") / "bug-hunt" / "recovery.json"
DEFAULT_PAUSE_SECONDS = 10
# time.sleep overflows past about 292 years, so a pause beyond this is a typo.
MAX_SLEEP_SECONDS = 9_223_372_036
RECOVERY_LENSES = (
    "ui-event",
    "configuration",
    "wiring",
    "persistence",
    "error-reporting",
    "test-contract",
)
FOLLOWUP_MESSAGE = (
    "The bug hunt is still running. This is the next inference pass. "
    "Read .hive/bug-hunt/AGENT_PROMPT.md and do one iteration, then end the turn. "
    "Open the first file in .hive/bug-hunt/rank-pass.json. "
    "Do not ask whether to continue. "
    "At the end, write .hive/bug-hunt/continue.json with file, scenario, outcome, "
    "and the pause, ceiling, committed count, and consecutive-empty count named in that script. "
    "Set active true unless the user asked to stop, the ceiling is reached, or the queue has no file left to open. "
    "In those cases set active false. The hook ends the hunt on the other stop conditions. "
    "The stop hook appends the rank row before it treats active false as a stop."
)
_ABORT_STATUSES = {"aborted", "cancelled", "canceled", "error"}
OWNER_REL = Path(".hive") / "bug-hunt" / "owner.json"
# A chat keeps its hunt this long past the pause without a reply ending. Then another chat may take it.
_OWNER_SECONDS = 7200
_HOSTS = ("cursor", "claude", "codex", "copilot", "manual")
_START_CONTEXT = (
    "The user asked for a bug hunt. Read .hive/bug-hunt/AGENT_PROMPT.md and do one iteration "
    "of that script, then end the turn."
)


def _is_active(value: object) -> bool:
    if value is True:
        return True
    if isinstance(value, int) and not isinstance(value, bool) and value == 1:
        return True
    if isinstance(value, float) and value == 1.0:
        return True
    if isinstance(value, str) and value.strip().lower() in {"true", "yes", "1"}:
        return True
    return False


def _coerce_pause(raw: object) -> int | None:
    """Whole numbers count, including numeric strings and 10.0. Anything else does not."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= MAX_SLEEP_SECONDS else None
    if isinstance(raw, float):
        if raw.is_integer() and 0 <= raw <= MAX_SLEEP_SECONDS:
            return int(raw)
        return None
    if isinstance(raw, str):
        text = raw.strip()
        try:
            value = int(text)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                return None
            if number.is_integer() and 0 <= number <= MAX_SLEEP_SECONDS:
                return int(number)
            return None
        return value if 0 <= value <= MAX_SLEEP_SECONDS else None
    return None


_PAUSE_IN_SCRIPT = re.compile(r"This run's pause is (\d+) seconds")


def pause_from_script(root: Path) -> int | None:
    """Pause written into the installed script, when the continue file omits it."""
    for rel in (Path(".cursor") / "commands" / "bug-hunt.md", Path("scripts") / "bug-hunt.md"):
        path = Path(root) / rel
        if not path.is_file():
            continue
        try:
            text = _read_state_text(path)
        except (OSError, UnicodeError):
            continue
        match = _PAUSE_IN_SCRIPT.search(text)
        if match:
            return int(match.group(1))
    return None


def plan_continue(state: object) -> tuple[int, dict]:
    """Return the wait and the hook payload. An inactive file does not restart the hunt."""
    if not isinstance(state, dict) or not _is_active(state.get("active")):
        return 0, {}
    pause = _coerce_pause(state.get("pause_seconds", DEFAULT_PAUSE_SECONDS))
    if pause is None:
        return 0, {}
    return pause, {"followup_message": FOLLOWUP_MESSAGE}


def _read_state_text(path: Path) -> str:
    """Read continue.json saved as UTF-8 (with or without BOM) or UTF-16.

    UTF-16 LE without a byte-order mark is still the continue file. Those
    bytes are valid UTF-8 because the extra bytes are NULs, so the stop hook
    used to treat an active hunt as missing and did not start the next pass.
    """
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if b"\x00" not in raw:
        return raw.decode("utf-8-sig")
    try:
        return raw.decode("utf-16-le")
    except UnicodeDecodeError:
        return raw.decode("utf-8-sig")


def _read_state(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(_read_state_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _empty_recovery() -> dict:
    return {
        "phase": "idle",
        "attempts": 0,
        "empty_streak": 0,
        "excluded_locations": [],
        "excluded_folders": [],
        "lenses_used": [],
        "coverage_by_folder": {},
        "last_empty_confidence": 1.0,
    }


def _read_recovery(root: Path) -> dict:
    path = Path(root) / RECOVERY_REL
    if not path.is_file():
        return _empty_recovery()
    try:
        value = json.loads(_read_state_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError, MemoryError, RecursionError):
        return _empty_recovery()
    if not isinstance(value, dict):
        return _empty_recovery()
    locations = value.get("excluded_locations", [])
    folders = value.get("excluded_folders", [])
    lenses = value.get("lenses_used", [])
    coverage = value.get("coverage_by_folder", {})
    attempts = value.get("attempts")
    streak = value.get("empty_streak")
    confidence = value.get("last_empty_confidence", 1.0)
    try:
        confidence = float(confidence)
    except (TypeError, ValueError, OverflowError):
        return _empty_recovery()
    valid = (
        value.get("phase") in {"idle", "recovery"}
        and isinstance(attempts, int) and not isinstance(attempts, bool) and 0 <= attempts <= 3
        and isinstance(streak, int) and not isinstance(streak, bool) and 0 <= streak <= 3
        and isinstance(locations, list) and len(locations) <= 128
        and isinstance(folders, list) and len(folders) <= 64
        and isinstance(lenses, list) and len(lenses) <= 6
        and isinstance(coverage, dict) and len(coverage) <= 64
        and 0.0 <= confidence <= 1.0
        and all(isinstance(item, str) and item and not item.startswith(("/", "\\")) and ":" not in item and ".." not in item.replace("\\", "/").split("/") for item in locations)
        and len({item.casefold() for item in locations}) == len(locations)
        and all(isinstance(item, str) and item for item in folders)
        and len({item.casefold() for item in folders}) == len(folders)
        and all(item in RECOVERY_LENSES for item in lenses)
        and len(set(lenses)) == len(lenses)
        and all(
            isinstance(key, str)
            and key
            and "/" not in key
            and "\\" not in key
            and ":" not in key
            and ".." not in key
            and isinstance(item, int)
            and not isinstance(item, bool)
            and item in (0, 1)
            for key, item in coverage.items()
        )
    )
    if not valid:
        return _empty_recovery()
    return {
        "phase": value["phase"],
        "attempts": attempts,
        "empty_streak": streak,
        "excluded_locations": list(locations),
        "excluded_folders": list(folders),
        "lenses_used": list(lenses),
        "coverage_by_folder": dict(coverage),
        "last_empty_confidence": confidence,
    }


def _write_recovery(root: Path, state: dict) -> None:
    path = Path(root) / RECOVERY_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _queue_has_candidate(root: Path, current_file: str = "") -> bool:
    path = Path(root) / Path(".hive") / "bug-hunt" / "rank-pass.json"
    try:
        payload = json.loads(_read_state_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError, MemoryError, RecursionError):
        return False
    if not isinstance(payload, dict) or not isinstance(payload.get("queue"), list):
        return False
    wanted = current_file.replace("\\", "/").casefold()
    for item in payload["queue"]:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("file") or "").replace("\\", "/").casefold()
        signals = item.get("signals")
        if not isinstance(signals, dict):
            signals = {}
        try:
            signal_present = any(
                float(signals.get(key, 0) or 0) != 0
                for key in ("recent_fix_commits", "thin_test", "wiring_hop", "dead_setting", "reverted", "split_stores")
            )
        except (TypeError, ValueError, OverflowError):
            signal_present = False
        try:
            changed = float(item.get("change") or 0) > 0
        except (TypeError, ValueError, OverflowError):
            changed = False
        if rel and rel != wanted and (bool(item.get("findings")) or signal_present or changed):
            return True
    return False


def _focus_note(summary: dict) -> str:
    """Where this pass starts inside the file. Hints only: the whole file is still reviewed."""
    parts: list[str] = []
    try:
        changed = float(summary.get("top_change") or 0) > 0
    except (TypeError, ValueError, OverflowError):
        changed = False
    if changed:
        parts.append(
            " It changed recently. Read its changed lines first "
            "(`git diff HEAD -- <file>` and `git log -p -3 -- <file>`), then the rest."
        )
    hits = summary.get("top_hits")
    if isinstance(hits, list):
        shown = [
            f"line {hit['line']} ({hit['text']})"
            for hit in hits
            if isinstance(hit, dict)
            and isinstance(hit.get("line"), int)
            and not isinstance(hit.get("line"), bool)
            and isinstance(hit.get("text"), str)
        ]
        if shown:
            parts.append(
                " Detector hints, not confirmed bugs: " + "; ".join(shown) + "."
            )
    settled = summary.get("top_settled")
    if isinstance(settled, int) and not isinstance(settled, bool) and settled > 0:
        parts.append(
            " An earlier pass found nothing in these same bytes, and every other "
            "file is already reviewed. Take a different angle than a plain reread."
        )
    return "".join(parts)


def _record_recovery_after_append(root: Path, state: dict) -> tuple[dict, bool]:
    recovery = _read_recovery(root)
    outcome = str(state.get("outcome") or "").strip().casefold()
    rel = str(state.get("file") or "").replace("\\", "/").lstrip("./")
    folder = rel.split("/", 1)[0] if "/" in rel else "."
    if outcome in {"committed", "skipped", "review-failed"}:
        recovery = _empty_recovery()
    elif outcome == "empty":
        raw_confidence = state.get("empty_confidence", 1.0)
        try:
            confidence = float(raw_confidence)
        except (TypeError, ValueError, OverflowError):
            confidence = 1.0
        if confidence != confidence or confidence in (float("inf"), float("-inf")):
            confidence = 1.0
        confidence = min(1.0, max(0.0, confidence))
        lens = state.get("recovery_lens")
        if recovery["phase"] == "recovery":
            recovery["attempts"] += 1
            recovery["empty_streak"] += 1
        else:
            try:
                consecutive_empty = int(state.get("consecutive_empty", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                consecutive_empty = 0
        if recovery["phase"] != "recovery" and consecutive_empty >= 2 and _queue_has_candidate(root, rel):
            recovery["phase"] = "recovery"
            recovery["attempts"] = 0
            recovery["empty_streak"] = 0
        if recovery["phase"] == "recovery":
            if rel and rel.casefold() not in {item.casefold() for item in recovery["excluded_locations"]}:
                recovery["excluded_locations"].append(rel)
            if folder.casefold() not in {item.casefold() for item in recovery["excluded_folders"]}:
                recovery["excluded_folders"].append(folder)
            if isinstance(lens, str) and lens in RECOVERY_LENSES and lens not in recovery["lenses_used"]:
                recovery["lenses_used"].append(lens)
            recovery["coverage_by_folder"][folder] = 1
        recovery["last_empty_confidence"] = confidence
        terminal = recovery["attempts"] >= 3 or not _queue_has_candidate(root, rel)
        if terminal:
            recovery = _empty_recovery()
        else:
            terminal = False
    else:
        return recovery, True
    try:
        _write_recovery(root, recovery)
    except (OSError, ValueError, TypeError, MemoryError) as exc:
        return {"phase": "error", "error": str(exc)}, False
    if outcome == "empty" and terminal:
        recovery["terminal"] = True
    return recovery, True


def find_hunt_root(start: Path | None = None) -> Path:
    """Repo that holds the continue file. Do not cross into a parent project."""
    if start is None:
        # The shared copy sits at <root>/.hive/bug-hunt/. An agent may have changed into a
        # nested repository, or out of the project, before its hook runs.
        home = Path(__file__).resolve().parent
        if home.name == "bug-hunt" and home.parent.name == ".hive":
            return home.parent.parent
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / CONTINUE_REL).is_file():
            return candidate
        if (
            (candidate / ".git").exists()
            or (candidate / ".cursor" / "hooks.json").is_file()
            or (candidate / ".hive" / "bug-hunt" / "AGENT_PROMPT.md").is_file()
        ):
            return candidate
    return current


def consume_continue(root: Path) -> None:
    """Clear a pending restart so a later stop does not start another pass."""
    path = Path(root) / CONTINUE_REL
    lock = path.with_name(path.name + ".lock")
    if not path.is_file() or not _acquire_lock(lock):
        return
    try:
        state = _read_state(path)
        if not isinstance(state, dict):
            return
        if not _is_active(state.get("active")) and "resume_pid" not in state:
            return
        state["active"] = False
        state.pop("resume_pid", None)
        state.pop("resume_deadline", None)
        _write_state(path, state)
    finally:
        _release_lock(lock)


def reset_hunt_counters(root: Path) -> None:
    """A new hunt starts its counts at 0.

    The pass reads continue.json to carry its counts forward. A file left by an
    earlier hunt would hand its empties to the new one, which then stops on its
    first empty file. The pause and ceiling stay. The hunt's first pass writes
    the rest.
    """
    path = Path(root) / CONTINUE_REL
    lock = path.with_name(path.name + ".lock")
    if not path.is_file() or not _acquire_lock(lock):
        return
    try:
        state = _read_state(path)
        if not isinstance(state, dict):
            return
        fresh = {key: state[key] for key in ("pause_seconds", "ceiling") if key in state}
        fresh.update({"active": False, "committed": 0, "consecutive_empty": 0})
        _write_state(path, fresh)
    finally:
        _release_lock(lock)


def _whole_count(raw: object) -> int | None:
    """A non-negative whole number. Booleans and fractions are not counts."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, float):
        if raw.is_integer() and raw >= 0:
            return int(raw)
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = int(text)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                return None
            if not number.is_integer():
                return None
            value = int(number)
        return value if value >= 0 else None
    return None


_LOCK_STALE_SECONDS = 30
_RESUME_GRACE_SECONDS = 30
_STILL_ACTIVE = 259
_ACCESS_DENIED = 5
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _pid_alive(pid: int) -> bool:
    """True when *pid* names a process that is still running.

    This file is copied into projects that do not have the package, so it keeps its own
    copy of ``hive_planner.pid_check.pid_alive``. A test holds the two bodies equal.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        try:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if handle:
                try:
                    code = ctypes.c_ulong()
                    if kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                        return int(code.value) == _STILL_ACTIVE
                    return True
                finally:
                    kernel.CloseHandle(handle)
            return ctypes.get_last_error() == _ACCESS_DENIED
        except Exception:  # noqa: BLE001 - a failed probe means "not provably alive"
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    except Exception:  # noqa: BLE001 - CPython can raise SystemError from os.kill; never abort the caller
        return False
    return True


def _lock_abandoned(lock: Path) -> bool:
    """A lock whose owner is gone can be taken. A live owner keeps it."""
    try:
        raw = lock.read_bytes().strip()
    except OSError:
        return False
    try:
        pid = int(raw)
    except ValueError:
        try:
            age = time.time() - lock.stat().st_mtime
        except OSError:
            return False
        return age >= _LOCK_STALE_SECONDS
    return not _pid_alive(pid)


def _acquire_lock(lock: Path) -> bool:
    """Exclusive claim. Steal only a lock whose owner is already gone."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    me = str(os.getpid()).encode()
    for _ in range(3):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if not _lock_abandoned(lock):
                return False
            stolen = lock.with_name(f"{lock.name}.steal-{os.getpid()}")
            try:
                os.replace(lock, stolen)
            except OSError:
                return False
            try:
                stolen.unlink()
            except OSError:
                pass
            continue
        try:
            os.write(fd, me)
        finally:
            os.close(fd)
        try:
            current = lock.read_bytes()
        except OSError:
            return False
        if current != me:
            return False
        return True
    return False


def _release_lock(lock: Path) -> None:
    try:
        if lock.is_file() and lock.read_bytes() != str(os.getpid()).encode():
            return
        lock.unlink()
    except OSError:
        return


def _stop_met(root: Path, state: dict) -> bool:
    committed_n = _whole_count(state.get("committed", 0))
    ceiling_n = _whole_count(state.get("ceiling"))
    empties_n = _whole_count(state.get("consecutive_empty", 0))
    ceiling_met = ceiling_n is not None and committed_n is not None and committed_n >= ceiling_n
    recovery = _read_recovery(root)
    if recovery.get("phase") == "recovery":
        empties_met = recovery.get("attempts", 0) >= 3 or not _queue_has_candidate(
            root, str(state.get("file") or "")
        )
    else:
        empties_met = (
            empties_n is not None
            and empties_n >= 2
            and not _queue_has_candidate(root, str(state.get("file") or ""))
        )
    return ceiling_met or empties_met or _is_active(state.get("stop"))


_ROW_OUTCOMES = {"committed", "skipped", "empty", "review-failed"}


def _outcome_unsaved(root: Path, state: dict) -> bool:
    """True when the token names a reviewed file that this hunt has not recorded yet.

    The hook marks a file opened when it appends that file's row. A token left
    over from an earlier pass names a file that is already in the opened list,
    so this stays false on every later stop and the ranker is not loaded.
    """
    rel = str(state.get("file") or "").strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel or str(state.get("outcome") or "").strip().casefold() not in _ROW_OUTCOMES:
        return False
    path = Path(root) / Path(".hive") / "bug-hunt" / "rank-pass.json"
    try:
        payload = json.loads(_read_state_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError, MemoryError, RecursionError):
        return False
    if not isinstance(payload, dict):
        return False
    opened = payload.get("opened")
    if opened is None:
        opened = []
    if not isinstance(opened, list):
        return False
    wanted = rel.casefold()
    for item in opened:
        if isinstance(item, str) and item.strip().replace("\\", "/").casefold() == wanted:
            return False
    return True


def _resume_abandoned(state: dict) -> bool:
    pid = state.get("resume_pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return False
    deadline = state.get("resume_deadline")
    if isinstance(deadline, (int, float)) and not isinstance(deadline, bool) and time.time() > float(deadline):
        return True
    return not _pid_alive(pid)


def hunt_waiting(root: Path) -> bool:
    """True while a stop hook is inside its pause for a running hunt.

    That hook holds the token by its process id. A hunt request that resets
    the token during the wait ends the running hunt: the waiting hook no
    longer finds its id and starts no pass.
    """
    state = _read_state(Path(root) / CONTINUE_REL)
    if not isinstance(state, dict):
        return False
    pid = state.get("resume_pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return False
    return not _resume_abandoned(state)


def _fill_pause(root: Path, state: dict) -> None:
    if "pause_seconds" not in state or _coerce_pause(state.get("pause_seconds")) is None:
        script_pause = pause_from_script(root)
        if script_pause is not None:
            state["pause_seconds"] = script_pause


def apply_continue(root: Path, *, sleep) -> dict:
    """Consume one continue token, wait its pause, and return the next-pass payload.

    The token is marked in-progress before the wait so a second hook does not
    start another pass. If this process dies during the wait, the next hook
    sees the dead owner and continues. After the wait, a stop or a newer token
    written in the meantime is left in place and does not get a followup.
    """
    path = Path(root) / CONTINUE_REL
    lock = path.with_name(path.name + ".lock")
    if not path.is_file() or not _acquire_lock(lock):
        return {}
    pause = 0
    payload: dict = {}
    try:
        state = _read_state(path)
        if not isinstance(state, dict):
            return {}
        abandoned = _resume_abandoned(state)
        if "resume_pid" in state and not abandoned:
            # Another hook is inside the pause for this pass. An editor that also loads another
            # editor's hooks runs both on one reply, and only one of them may save the row.
            return {}
        if not _is_active(state.get("active")) and not abandoned:
            # A pass that wrote active false still reviewed its file. Its row is
            # kept when the pass judged a stop the hook's own test does not see.
            if _stop_met(root, state) or _outcome_unsaved(root, state):
                _save_stopped_row(root, state)
            return {}
        _fill_pause(root, state)
        if _stop_met(root, state):
            _deactivate_after_rank_row(root, path, state)
            return {}
        planned = dict(state)
        planned["active"] = True
        pause, payload = plan_continue(planned)
        if not payload:
            state["active"] = False
            state.pop("resume_pid", None)
            state.pop("resume_deadline", None)
            _write_state(path, state)
            return {}
        if abandoned:
            pause = 0
        state["active"] = False
        state["resume_pid"] = os.getpid()
        state["resume_deadline"] = time.time() + pause + _RESUME_GRACE_SECONDS
        _write_state(path, state)
    finally:
        _release_lock(lock)
    if not payload:
        return {}
    if pause > 0:
        sleep(pause)
    if not _acquire_lock(lock):
        return {}
    try:
        state = _read_state(path)
        if not isinstance(state, dict) or state.get("resume_pid") != os.getpid():
            return {}
        if _stop_met(root, state):
            _deactivate_after_rank_row(root, path, state)
            return {}
        state.pop("resume_pid", None)
        state.pop("resume_deadline", None)
        payload = _with_rank_queue(root, state, payload)
        state["active"] = False
        _write_state(path, state)
    finally:
        _release_lock(lock)
    return payload


def _deactivate_after_rank_row(root: Path, path: Path, state: dict) -> None:
    """Append this pass's rank row, then mark the token used so a later hook does not skip the row."""
    _save_stopped_row(root, state)
    state["active"] = False
    state.pop("resume_pid", None)
    state.pop("resume_deadline", None)
    _write_state(path, state)


def _save_stopped_row(root: Path, state: dict) -> None:
    """The pass that meets a stop still keeps its outcome row. It does not start another pass."""
    try:
        from hive_planner.bug_hunt import save_stopped_outcome

        result = save_stopped_outcome(root, state)
    except Exception as exc:
        print(f"[bug_hunt_continue] stop row failed: {exc}", file=sys.stderr)
        return
    if result.get("missing_outcome") and not result.get("appended"):
        print(
            "[bug_hunt_continue] stop row was not written.",
            file=sys.stderr,
        )
    if result.get("appended") and str(state.get("outcome") or "").strip().casefold() in {
        "committed",
        "skipped",
        "empty",
        "review-failed",
    }:
        _record_recovery_after_append(root, state)


def _with_rank_queue(root: Path, state: dict, payload: dict) -> dict:
    """Rebuild, score unopened files, and name the file this pass opens.

    A ranking failure still starts the pass. The draw is not written.
    """
    message = payload.get("followup_message")
    if not isinstance(message, str):
        return payload
    try:
        from hive_planner.bug_hunt import advance_rank_pass

        summary = advance_rank_pass(root, state, fresh=False)
    except Exception as exc:
        payload = dict(payload)
        payload["followup_message"] = (
            message
            + f" Rank rebuild failed ({exc}). Read .hive/bug-hunt/rank-pass.json "
            "or restart the hunt. Do not rebuild the weights yourself."
        )
        return payload
    if summary.get("appended"):
        recovery, ok = _record_recovery_after_append(root, state)
        if not ok:
            state["_recovery_write_failed"] = True
            state["active"] = False
            return {}
        if recovery.get("phase") == "recovery":
            try:
                summary = advance_rank_pass(root, state, fresh=False)
            except Exception as exc:
                print(
                    f"[bug_hunt_continue] Recovery queue rebuild failed ({exc}); the hunt is stopped.",
                    file=sys.stderr,
                )
                state["active"] = False
                return {}
        if recovery.get("terminal"):
            state["active"] = False
            return {}
        if recovery.get("phase") == "idle" and (
            str(state.get("outcome") or "").casefold() == "empty"
            and (_whole_count(state.get("consecutive_empty", 0)) or 0) >= 2
            and not _queue_has_candidate(root, str(state.get("file") or ""))
        ):
            state["active"] = False
            return {}
        if recovery.get("phase") == "idle" and int(recovery.get("attempts", 0)) >= 3:
            state["active"] = False
            return {}
    top = str(summary.get("top") or "")
    if top:
        note = (
            f" Open `{top}` first. The queue is .hive/bug-hunt/rank-pass.json. "
            "Do not rebuild the weights yourself."
        ) + _focus_note(summary)
    else:
        note = " The ranker found no qualifying unopened file."
    payload = dict(payload)
    payload["followup_message"] = message + note
    return payload


def _prompt_text(raw: str) -> str | None:
    if not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or "status" in parsed:
        return None
    prompt = parsed.get("prompt")
    return prompt if isinstance(prompt, str) else None


def _status(raw: str) -> str:
    if not raw.strip():
        return ""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    if not isinstance(parsed, dict):
        return ""
    return str(parsed.get("status") or "").strip().lower()


def _payload_dict(raw: str) -> dict:
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _session_of(payload: dict) -> str:
    """The calling chat: Claude and Codex send session_id, Copilot sessionId, Cursor conversation_id."""
    for key in ("conversation_id", "session_id", "sessionId"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _claim(root: Path, host: str, session: str) -> None:
    try:
        _write_state(root / OWNER_REL, {"host": host, "session": session, "at": time.time()})
    except OSError as exc:
        print(f"[bug_hunt_continue] hunt owner was not saved: {exc}", file=sys.stderr)


def _release(root: Path) -> None:
    try:
        (root / OWNER_REL).unlink(missing_ok=True)
    except OSError:
        pass


def _owned_elsewhere(root: Path, host: str, session: str) -> bool:
    """True when another chat holds this hunt. Its replies and aborts are not ours to act on."""
    owner = _read_state(root / OWNER_REL)
    if not owner:
        return False
    at = owner.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return False
    state = _read_state(root / CONTINUE_REL) or {}
    pause = _coerce_pause(state.get("pause_seconds")) or 0
    if time.time() - at > pause + _OWNER_SECONDS:
        return False
    if owner.get("host") != host:
        return True
    theirs = owner.get("session")
    return bool(theirs) and bool(session) and theirs != session


def _start_hunt(root: Path) -> None:
    """Reset the counts and queue the first pass, unless a hunt is between two passes."""
    from hive_planner.bug_hunt import advance_rank_pass

    try:
        reset_hunt_counters(root)
    except Exception as exc:
        print(f"[bug_hunt_continue] hunt start reset failed: {exc}", file=sys.stderr)
    advance_rank_pass(root, None, fresh=True)


def _on_prompt(prompt: str, host: str, session: str) -> dict:
    """A hunt request starts one. Returns what the host should add to the chat."""
    # Codex and Copilot send the stop hook's own instruction back as the next prompt.
    if prompt.startswith(FOLLOWUP_MESSAGE[:40]):
        return {}
    try:
        from hive_planner.bug_hunt import is_bug_hunt_request

        if not is_bug_hunt_request(prompt):
            return {}
        root = find_hunt_root()
        if hunt_waiting(root):
            # A hunt is between two passes. Its token, queue, and counts stay as they are.
            print(
                "[bug_hunt_continue] a hunt is waiting its pause; this request does not reset it.",
                file=sys.stderr,
            )
            return {}
        _claim(root, host, session)
        _start_hunt(root)
    except Exception as exc:
        print(f"[bug_hunt_continue] hunt start rank failed: {exc}", file=sys.stderr)
        return {}
    if host not in ("claude", "codex"):
        # Cursor has an always-on rule and Copilot an instructions file. Copilot also drops
        # context added by a hook from a config file.
        return {}
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": _START_CONTEXT}}


def _on_stop(raw: str, host: str, session: str) -> dict:
    root = find_hunt_root()
    if _owned_elsewhere(root, host, session):
        return {}
    if _status(raw) in _ABORT_STATUSES:
        consume_continue(root)
        _release(root)
        return {}
    if _is_active((_read_state(root / CONTINUE_REL) or {}).get("active")):
        _claim(root, host, session)
    payload = apply_continue(root, sleep=time.sleep)
    message = payload.get("followup_message")
    if not message:
        if not hunt_waiting(root):
            _release(root)
        return {}
    _claim(root, host, session)
    return payload if host == "cursor" else {"decision": "block", "reason": message}


def _manual(start: bool) -> int:
    """The agent runs this itself where no hook exists. Plain text in place of a hook payload."""
    root = find_hunt_root()
    # Neither a start nor a step may cancel a pass that is waiting.
    if hunt_waiting(root):
        print("This hunt is already waiting between two passes. Nothing changed. Stop here.")
        return 0
    if start:
        _claim(root, "manual", "")
        _start_hunt(root)
        print("The files are queued. Read .hive/bug-hunt/AGENT_PROMPT.md and do one iteration.")
        return 0
    if _owned_elsewhere(root, "manual", ""):
        print("Another chat holds this hunt. Nothing changed. Stop here. --start begins a new hunt instead.")
        return 0
    message = apply_continue(root, sleep=time.sleep).get("followup_message")
    if not message:
        _release(root)
        print("The bug hunt has ended.")
        return 0
    _claim(root, "manual", "")
    print(message)
    return 0


def _read_payload_text() -> str:
    """Editors send UTF-8. A Windows pipe would otherwise be read in the console code page."""
    if sys.stdin.isatty():
        return ""
    reconfigure = getattr(sys.stdin, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8-sig", errors="replace")
    return sys.stdin.read()


def _host_arg(argv: list[str]) -> str:
    for index, item in enumerate(argv[:-1]):
        if item == "--host" and argv[index + 1] in _HOSTS:
            return argv[index + 1]
    return "cursor"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    host = _host_arg(args)
    if host == "manual":
        # The instruction can quote source lines the console code page cannot print.
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")
        try:
            return _manual("--start" in args)
        except Exception as exc:  # noqa: BLE001 - the agent reads why and stops
            print(f"The bug hunt could not continue: {exc}")
            return 1
    try:
        raw = _read_payload_text()
        data = _payload_dict(raw)
        # Cursor can also load Claude's hooks. Its own entry answers for it.
        if host != "cursor" and "cursor_version" in data:
            if (find_hunt_root() / ".cursor" / "hooks" / "bug_hunt_continue.py").is_file():
                print(json.dumps({}), flush=True)
                return 0
            host = "cursor"
        session = _session_of(data)
        prompt = _prompt_text(raw)
        result = _on_stop(raw, host, session) if prompt is None else _on_prompt(prompt, host, session)
        print(json.dumps(result), flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001 — hooks must fail open with JSON
        print(f"[bug_hunt_continue] failed: {exc}", file=sys.stderr)
        print(json.dumps({}), flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
