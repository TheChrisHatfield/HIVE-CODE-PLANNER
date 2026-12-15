"""The editors and agents a bug hunt can run in, and the files each one needs (bug-hunt R16).

The hunt itself (ranking, rank rows, recovery, the script) is the same everywhere. A host only
decides where the continue hook is registered and how the agent is told to start. The hook takes
the host as ``--host`` and speaks that host's JSON; see ``bug_hunt_continue``.

Cursor keeps its own installer in ``bug_hunt``. Hook contracts checked 2026-12-12:
https://code.claude.com/docs/en/hooks, https://learn.chatgpt.com/docs/hooks,
https://docs.github.com/en/copilot/reference/hooks-reference
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from hive_planner.text_files import read_text

HOOK_REL = Path(".hive") / "bug-hunt" / "bug_hunt_continue.py"
PACKET = ".hive/bug-hunt/AGENT_PROMPT.md"
MARK = "<!-- Written by Hive Planner bug-hunt. Edits are replaced. -->"
_SCRIPT_NAME = "bug_hunt_continue.py"
# Only a command that runs our installed copy is ours. A person may have a script of the same name.
_OUR_SCRIPT = HOOK_REL.as_posix()


class HostError(Exception):
    """A host's files could not be written."""


@dataclass(frozen=True)
class Host:
    key: str
    name: str
    hooks_file: str  # "" means the host has no hook and the agent runs the script itself
    entry_files: tuple[str, ...]
    note: str = ""


HOSTS: dict[str, Host] = {
    host.key: host
    for host in (
        Host("cursor", "Cursor", ".cursor/hooks.json", (".cursor/commands/bug-hunt.md",)),
        Host(
            "claude",
            "Claude Code",
            ".claude/settings.local.json",
            (".claude/commands/bug-hunt.md", ".claude/rules/bug-hunt.md"),
            "Restart chats that were open before the install. Devin reads these hooks too.",
        ),
        Host(
            "codex",
            "Codex",
            ".codex/hooks.json",
            (),
            "Codex runs project hooks only in a project you have trusted. If saying `bug hunt` does not "
            "start one, say: read .hive/bug-hunt/AGENT_PROMPT.md and do one iteration.",
        ),
        Host(
            "copilot",
            "GitHub Copilot",
            ".github/hooks/hive-bug-hunt.json",
            (".github/instructions/bug-hunt.instructions.md",),
            "Copilot ends a turn after 8 continuations in a row. If it stops there, say `bug hunt` to start again; the counts start over.",
        ),
        Host(
            "manual",
            "Any other agent",
            "",
            (".hive/bug-hunt/MANUAL.md",),
            "No hook. Tell the agent to follow .hive/bug-hunt/MANUAL.md.",
        ),
    )
}


def parse_hosts(raw: object) -> tuple[str, ...]:
    """Host keys from a name, a comma list, or a sequence. ``all`` means every host."""
    if raw is None:
        return ()
    items = [raw] if isinstance(raw, str) else list(raw)
    keys: list[str] = []
    for item in items:
        for part in str(item).split(","):
            key = part.strip().lower()
            if not key:
                continue
            if key == "all":
                keys.extend(HOSTS)
            elif key in HOSTS:
                keys.append(key)
            else:
                raise HostError(f"unknown host {key!r}: choose from {', '.join(HOSTS)}, or all")
    return tuple(dict.fromkeys(keys))


def _manual_text() -> str:
    run = f"py -3.11 {HOOK_REL.as_posix()} --host manual"
    return (
        f"{MARK}\n\n# Bug hunt in an agent without a stop hook\n\n"
        f"1. To start a hunt, run `{run} --start`. It queues the files.\n"
        f"2. Read `{PACKET}` and do one iteration of that script.\n"
        f"3. Where the script says to end the turn, run `{run}` instead. It saves the pass, waits the pause, "
        "and prints the next instruction.\n"
        "4. Do what it prints. When it prints that the hunt has ended, report the results and stop.\n"
    )


def _claude_command() -> str:
    return (
        "---\ndescription: Start or continue the bug hunt\n---\n\n"
        f"{MARK}\n\nRead `{PACKET}` and do one iteration of that script, then end the turn.\n"
    )


def _start_rule(header: str) -> str:
    return (
        f"{header}{MARK}\n\n# Bug hunt trigger\n\n"
        "When the user asks to run a bug hunt (also: hunt for bugs, /bug-hunt, loop to fix bugs), read "
        f"`{PACKET}` and do one iteration of that script, then end the turn. The stop hook starts the next pass. "
        "Do not ask whether to continue. A question about the bug hunt, or a request to stop or review it, "
        "does not start one. \"Bug hunt light\" or \"light bug hunt\" is a different, smaller loop, not this one.\n"
    )


def _entry_text(rel: str) -> str:
    if rel == ".hive/bug-hunt/MANUAL.md":
        return _manual_text()
    if rel == ".claude/commands/bug-hunt.md":
        return _claude_command()
    if rel.startswith(".github/"):
        return _start_rule('---\napplyTo: "**"\n---\n\n')
    return _start_rule("")


def _claude_hooks(timeout: int) -> dict[str, dict]:
    def entry(seconds: int) -> dict:
        return {
            "hooks": [
                {
                    "type": "command",
                    "command": "py",
                    "args": ["-3.11", "${CLAUDE_PROJECT_DIR}/" + HOOK_REL.as_posix(), "--host", "claude"],
                    "timeout": seconds,
                }
            ]
        }

    return {"Stop": entry(timeout), "UserPromptSubmit": entry(timeout)}


def _codex_hooks(root: Path, timeout: int) -> dict[str, dict]:
    # Codex documents no project-folder variable and runs hooks from the session's folder.
    command = f'py -3.11 "{(root / HOOK_REL).as_posix()}" --host codex'
    entry = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    return {"Stop": entry, "UserPromptSubmit": entry}


def _copilot_hooks(timeout: int) -> dict[str, dict]:
    entry = {
        "type": "command",
        "command": f"py -3.11 {HOOK_REL.as_posix()} --host copilot",
        "cwd": ".",
        "timeoutSec": timeout,
    }
    return {"agentStop": entry, "userPromptSubmitted": entry}


def _wanted_hooks(root: Path, key: str, timeout: int) -> dict[str, dict]:
    if key == "claude":
        return _claude_hooks(timeout)
    if key == "codex":
        return _codex_hooks(root, timeout)
    return _copilot_hooks(timeout)


def _is_ours(item: object) -> bool:
    # A Windows path typed with backslashes is doubled by json.dumps.
    return _OUR_SCRIPT in json.dumps(item).replace("\\\\", "/")


def _without_ours(item: object) -> object | None:
    """*item* minus our command. A group that also holds a person's hook keeps that hook."""
    if isinstance(item, dict) and isinstance(item.get("hooks"), list):
        handlers = [handler for handler in item["hooks"] if not _is_ours(handler)]
        if len(handlers) == len(item["hooks"]):
            return item
        return {**item, "hooks": handlers} if handlers else None
    return None if _is_ours(item) else item


def hooks_document(root: Path, key: str) -> dict:
    """The host's hook file as it is. A broken one raises before anything is written."""
    path = Path(root) / HOSTS[key].hooks_file
    if not path.is_file():
        return {}
    try:
        data = json.loads(read_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HostError(f"existing {HOSTS[key].hooks_file} is not valid JSON: {path}") from exc
    if not isinstance(data, dict):
        raise HostError(f"existing {HOSTS[key].hooks_file} is not a JSON object: {path}")
    # An unexpected shape may still be something the person relies on. Leave it for them to fix.
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise HostError(f'"hooks" in {HOSTS[key].hooks_file} is not an object: {path}')
    for event in _wanted_hooks(Path(root), key, 0):
        if not isinstance(hooks.get(event, []), list):
            raise HostError(f'"hooks.{event}" in {HOSTS[key].hooks_file} is not a list: {path}')
    return data


def register_hooks(root: Path, key: str, timeout: int) -> bool:
    """Add or refresh this hunt's two entries and keep every other one. True when the file changed."""
    data = hooks_document(root, key)
    before = json.dumps(data, sort_keys=True)
    if key == "copilot":
        data.setdefault("version", 1)
    hooks = data.setdefault("hooks", {})
    for event, entry in _wanted_hooks(Path(root), key, timeout).items():
        others = [kept for item in hooks.get(event, []) if (kept := _without_ours(item)) is not None]
        hooks[event] = [*others, entry]
    if json.dumps(data, sort_keys=True) == before:
        return False
    _write(Path(root) / HOSTS[key].hooks_file, json.dumps(data, indent=2) + "\n")
    return True


def hooks_registered(root: Path, key: str) -> bool:
    try:
        hooks = hooks_document(root, key).get("hooks")
    except HostError:
        return False
    if not isinstance(hooks, dict):
        return False
    events = _wanted_hooks(Path(root), key, 0)
    return all(isinstance(hooks.get(event), list) and any(map(_is_ours, hooks[event])) for event in events)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def _write_entry(path: Path, text: str) -> bool:
    """Write a start file. A file the person wrote themselves is left alone."""
    if path.is_file():
        try:
            current = read_text(path).replace("\r\n", "\n")
        except (OSError, UnicodeError):
            return False
        # A copy made by "Settings -> Agent access" carries Hive's other marker and may be replaced.
        if current == text or "<!-- Written by Hive Planner" not in current:
            return False
    _write(path, text)
    return True


def write_host(root: Path, key: str, *, hook_source: str, timeout: int) -> list[str]:
    """Write one non-Cursor host's files. Returns the paths that changed."""
    host = HOSTS[key]
    root = Path(root)
    written: list[str] = []
    script = root / HOOK_REL
    if not script.is_file() or script.read_text(encoding="utf-8", errors="replace") != hook_source:
        _write(script, hook_source)
        written.append(HOOK_REL.as_posix())
    for rel in host.entry_files:
        if _write_entry(root / rel, _entry_text(rel)):
            written.append(rel)
    if host.hooks_file and register_hooks(root, key, timeout):
        written.append(host.hooks_file)
    return written


def installed_hosts(root: Path) -> tuple[str, ...]:
    """The hosts this project already has a hunt in, so a refresh keeps the same ones."""
    root = Path(root)
    found: list[str] = []
    if (root / ".cursor" / "hooks" / _SCRIPT_NAME).is_file():
        found.append("cursor")
    for key, host in HOSTS.items():
        if key == "cursor":
            continue
        if host.hooks_file:
            if hooks_registered(root, key):
                found.append(key)
        elif (root / host.entry_files[0]).is_file():
            found.append(key)
    return tuple(found)


def missing_host_files(root: Path, key: str) -> list[str]:
    """Relative paths a non-Cursor host still lacks."""
    host = HOSTS[key]
    root = Path(root)
    missing = [HOOK_REL.as_posix()] if not (root / HOOK_REL).is_file() else []
    missing += [rel for rel in host.entry_files if not (root / rel).is_file()]
    if host.hooks_file and not hooks_registered(root, key):
        missing.append(f"{host.hooks_file}#hooks")
    return missing
