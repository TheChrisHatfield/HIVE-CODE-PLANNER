"""Bug hunt light (controls-cards R31): a search, fix and review loop the chat carries itself.

No ranking, hook or state. A chat starts it from the Controls Run button, which writes a run file for that chat (`run_path`), or from
the person typing a name for it, which the installed rule and command cover. Any wording that puts "light"
next to "bug hunt" means this loop and never the full hunt.
"""

from __future__ import annotations

import re
from pathlib import Path

PHRASE = "bug hunt light"
RUN_PATH = Path(".hive") / "bug-hunt-light" / "RUN.md"
COMMAND_PATH = Path(".cursor") / "commands" / "bug-hunt-light.md"
RULE_PATH = Path(".cursor") / "rules" / "bug-hunt-light.mdc"
DEFAULT_LOOPS = 5
DEFAULT_PAUSE = 2
MAX_LOOPS = 100
MAX_PAUSE = 600
_MARK = "<!-- Written by Hive Planner bug-hunt-light. Edits are replaced. -->"

_LIGHT = r"(?:light(?:[\s-]*weight)?|lite)"
_HUNT = r"(?:bu(?:g|ng|n)?[\s\-_]*hun(?:t(?:s|ing)?)?|hunt(?:ing)?\s+(?:for\s+)?bugs)"
_GAP = r"""[\s\-_:("'\[*`]*"""  # punctuation that can sit between the words
# No comma or full stop in the gap: "run a bug hunt, light on commentary" asks for the full hunt.
_REQUEST = re.compile(
    rf"(?i)(?<![a-z]){_LIGHT}{_GAP}(?:version\s+of\s+(?:the\s+|a\s+)?)?{_HUNT}(?![a-z])"
    rf"|(?<![a-z]){_HUNT}{_GAP}(?:in\s+)?{_LIGHT}(?![a-z])"
    rf"|(?<![a-z]){_HUNT}\s*,\s*{_LIGHT}\s+(?:version|mode)\b"  # after a comma only these still mean it
    rf"|(?<![a-z])bug?{_GAP}{_LIGHT}{_GAP}hunt(?:ing)?(?![a-z])"
)


def is_light_request(text: str) -> bool:
    """True when the text names the light loop, in either word order."""
    return bool(_REQUEST.search(str(text or "")))


def _script(intro: str, total: str, pause_step: str) -> str:
    return f"""# Bug hunt light

{intro}

This loop is complete in itself. Do not start the full bug hunt, run this project's other loop scripts, or
write their state files.

## Each loop, as its own pass

1. Search: pick a place not yet checked, or the one the last loop's result points to. Read it and trace it with real inputs.
2. Confirm: prove a suspected bug with a concrete check (a test, a small probe, the caller's code). A suspicion alone is not a bug.
3. Code: fix what you confirmed, with the smallest change that holds.
4. Review: read your own change again, run the tests that cover it, and fix what that turns up.
5. Report one line: "Loop k of {total}: what was checked, what was found (or nothing)".
6. Unless this was the last loop, {pause_step}

## Rules

- Run all {total} loops without waiting to be asked. Never count several loops as one.
- Do not commit, push, or delete files. Leave the fixes in the working tree for the operator.
- If you have to stop early, say how many loops really ran and why.

After the last loop, list the bugs found and fixed, the files changed, and what was not checked. The run is over.
"""


def _wait(seconds: str) -> str:
    return (f'wait {seconds} seconds (`py -3.11 -c "import time; time.sleep({seconds})"`, with a command timeout '
            "longer than the wait), then go on.")


_NO_FOCUS = "Nothing in particular: start with the files changed since the last commit, then the rest of the project."


def run_text(loops: int, pause: int, focus: str) -> str:
    """What the chat reads for a run sent by the Run button: every setting filled in."""
    # a text box can hand an emoji over as two halves, which no file can hold: join them
    focus = " ".join(focus.encode("utf-16", "surrogatepass").decode("utf-16", "replace").split())
    intro = (f"Sent from HIVE Planner Controls. Loops: {loops}. Seconds between loops: {pause}.\n\n"
             f"What to look for, as the operator typed it: {focus or _NO_FOCUS}")
    return _script(intro, str(loops), _wait(str(pause)) if pause else "go straight on.")


def command_text() -> str:
    """What the chat reads when the person typed the request: the settings come from their message."""
    intro = f"""The person asked for this in chat. Take the settings from their message:

- N, the number of loops (1 to {MAX_LOOPS}). Not said: {DEFAULT_LOOPS}.
- S, the seconds between loops (0 to {MAX_PAUSE}). Not said: {DEFAULT_PAUSE}. With 0, do not wait.
- What to look for: the rest of their request. Not said: the files changed since the last commit, then the rest of the project.

For example, `{PHRASE} 10 loops 5 seconds the save button` is N = 10, S = 5, looking at the save button.
State the three settings in one line before the first loop."""
    return ("---\ndescription: Short search, fix and review loop (bug hunt light, light bug hunt)\n---\n\n"
            f"{_MARK}\n\n" + _script(intro, "N", _wait("S")))


def rule_text() -> str:
    return f"""---
description: Run the light bug loop when the person says bug hunt light or light bug hunt
alwaysApply: true
---

{_MARK}

# Bug hunt light trigger

A request that puts "light" (or "lite", "lightweight") together with "bug hunt", in any order ("bug hunt light",
"light bug hunt", "bug-hunt-light", "/bug-hunt-light"), means this loop. It is not the full bug hunt: do not read
or follow the full hunt's script or rule for it.

- If the message names a `RUN` file in `{RUN_PATH.parent.as_posix()}/` (the Run button does), read that file and follow it.
- Otherwise read `{COMMAND_PATH.as_posix()}` and follow it.

A question about the loop, or a request to stop, review, or change it, does not start it.
"""


def _state_folder(root: Path) -> Path:
    """The loop's `.hive` folder. It stays when someone removes the loop, so Update knows not to add it again."""
    folder = root / RUN_PATH.parent
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.is_file():  # a sent run must not read as unsaved work to CodeSpec
        ignore.write_text("*\n", encoding="utf-8")
    return folder


def install(root: Path) -> list[str]:
    """Write the files that make a typed request work, for Cursor and Claude Code. Returns what changed.

    A file without our marker line is the person's own and is left alone."""
    from hive_planner.launcher import (
        ide_agent_files as agents,  # it imports the launcher package
    )

    _state_folder(root)
    written: list[str] = []

    def put(path: Path, text: str, mark: str) -> None:
        target = root / path
        if target.is_file():
            current = target.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            if current == text or mark not in current:
                return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        written.append(path.as_posix())

    put(COMMAND_PATH, command_text(), _MARK)
    put(RULE_PATH, rule_text(), _MARK)
    # Claude Code reads its own folders; copy from whatever the two files above now hold
    put(*agents._command_file("claude", root / COMMAND_PATH), agents._MARKER)
    put(*agents._rule_file("claude", agents._read_rule(root / RULE_PATH)), agents._MARKER)
    return written


def run_path(chat: str = "") -> Path:
    """One run file per chat, so a press for one chat cannot change what another has yet to read."""
    name = re.sub(r"[^A-Za-z0-9-]+", "-", chat).strip("-")[:60]
    return RUN_PATH.with_name(f"RUN-{name}.md") if name else RUN_PATH


def write_run(root: Path, loops: int, pause: int, focus: str, chat: str = "") -> Path:
    """Write the file one press of Run sends the chat to, and return its path from the project root.
    The folder ignores itself in git."""
    path = _state_folder(root) / run_path(chat).name
    path.write_text(run_text(loops, pause, focus), encoding="utf-8", newline="\n")
    return run_path(chat)
