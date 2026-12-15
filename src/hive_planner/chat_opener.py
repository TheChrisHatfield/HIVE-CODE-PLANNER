"""Open a new chat in an editor by keyboard (R140). No editor or model vendor is required.

A recipe is a list of steps: press keys, paste text, pause. Each editor's recipe opens its command palette,
runs its new-chat command, pastes the line and sends it. Keys go only to that editor's window for this project:
if another window comes to the front, or Esc is pressed, the run stops.

The person may change recipes in `openers.json` in their own Hive settings folder, never in the project: a
cloned repository must not be able to choose what gets typed on this computer. Windows only.
"""

from __future__ import annotations

import json
import re
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from hive_planner import pager

PROMPT = "{prompt}"


def _palette(command: str) -> list[list]:
    return [["keys", "ctrl+shift+p"], ["pause", 0.6], ["paste", command], ["pause", 0.8], ["keys", "enter"],
            ["pause", 2.5], ["paste", PROMPT], ["pause", 0.5], ["keys", "enter"]]


# `other_ide`: the chat joins with `--other-ide` (it has no Claude Code session id)
RECIPES: dict[str, dict] = {
    "claude": {"label": "Claude Code in VS Code", "exe": ["code.exe", "code - insiders.exe", "cursor.exe"],
               "other_ide": False, "steps": _palette("Claude Code: Open in New Tab"),
               # groups are made by mouse only, so the person is told how; `{team}` is the cluster's name
               "group_hint": "To group them: in Claude Code's session list, Ctrl-click the team's chats, right-click, "
                             "add them to a new group and name it {team}."},
    "vscode": {"label": "VS Code chat", "exe": ["code.exe", "code - insiders.exe"], "other_ide": True,
               "steps": _palette("Chat: New Chat Editor")},
    "cursor": {"label": "Cursor", "exe": ["cursor.exe"], "other_ide": True, "steps": _palette("New Agent")},
    "zed": {"label": "Zed", "exe": ["zed.exe"], "other_ide": True, "steps": _palette("agent: new thread")},
}


def recipes_file() -> Path:
    from hive_planner.launcher.config import config_path

    return config_path().with_name("openers.json")


_KEY = re.compile(r"(?:(?:ctrl|shift|alt|win)\+)*(?:[a-z0-9/?]|enter|esc|tab|space|f(?:1[0-2]|[1-9]))")


def title_names(title: str, project: str) -> bool:
    """Whether a window title has the project folder as one whole part, so `app` never takes `my-app2`."""
    between = r"\s+[-\u2013\u2014|]\s+"
    # the editor's own name at the end of a title is not a folder: a project called `cursor` must not take every window
    title = re.sub(rf"{between}(?:visual studio code(?:{between}insiders)?|cursor|zed)\s*$", "", title.strip(),
                   flags=re.IGNORECASE)
    extra = r"(?:\s*(?:\([^()]*\)|\[[^\[\]]*\]))*"  # "(Workspace)", "[Administrator]"
    # searched in the whole title, not in split parts: a folder name may hold " - ", "|" or brackets itself
    pattern = rf"(?:^|{between}){re.escape(project.lower())}{extra}(?={between}|$)"
    return re.search(pattern, title.lower().strip()) is not None


def title_rank(title: str, project: str) -> int:
    """2 when the folder is where editors put it (just before the editor's name), 1 when it is another whole part
    of the title, 0 otherwise. A chat's own title can hold a project's name: the first kind wins."""
    if not title_names(title, project):
        return 0
    last = re.sub(r"\s+[-\u2013\u2014|]\s+(?:visual studio code.*|cursor|zed)\s*$", "", title.strip(),
                  flags=re.IGNORECASE)
    return 2 if re.search(rf"(?:^|[-\u2013\u2014|]\s+){re.escape(project)}(?:\s*[(\[][^()\[\]]*[)\]])*$", last,
                          re.IGNORECASE) else 1


def _check(name: str, entry: dict) -> None:
    """A recipe that would fail partway through typing is refused before anything is typed."""
    def step_ok(step: object) -> bool:
        if not isinstance(step, list) or len(step) != 2:
            return False
        kind, value = step
        if kind == "pause":
            return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 30
        return isinstance(value, str) and (kind == "paste" or (kind == "keys" and bool(_KEY.fullmatch(value.lower()))))

    exes, steps = entry.get("exe"), entry.get("steps")
    if not (isinstance(exes, list) and exes and all(isinstance(e, str) and e for e in exes)):
        raise ValueError(f"{name!r}: `exe` is a list of program names, such as [\"zed.exe\"]")
    if not (isinstance(steps, list) and steps and all(step_ok(s) for s in steps)):
        raise ValueError(f"{name!r}: `steps` is a list of [\"keys\", \"ctrl+shift+p\"], [\"paste\", text] "
                         "or [\"pause\", seconds up to 30]")
    if not any(s[0] == "paste" and PROMPT in s[1] for s in steps):
        raise ValueError(f"{name!r}: no step pastes {PROMPT}, so the new chat would be told nothing")
    if not (isinstance(entry.get("other_ide"), bool) and isinstance(entry.get("label"), str)):
        raise TypeError(f"{name!r}: `other_ide` is true or false and `label` is text")


def load_recipes(path: Path | None = None) -> dict[str, dict]:
    """The built-in recipes with the person's changes over them."""
    path = path or recipes_file()
    merged = {key: dict(value) for key, value in RECIPES.items()}
    if not path.is_file():
        return merged
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))  # Notepad may add a byte-order mark
        for key, value in data.items():
            entry = {**merged.get(key, {"label": key, "other_ide": True}), **value}
            _check(key, entry)
            merged[key] = entry
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise pager.PagerError(f"{path}: {exc}") from exc
    return merged


class Opener:
    """Runs one editor's recipe against a `desktop` (the real one, or a test's)."""

    def __init__(self, key: str, desktop: object | None = None, recipes: dict | None = None,
                 sleep=time.sleep) -> None:
        recipes = recipes or load_recipes()
        if key not in recipes:
            raise pager.PagerError(f"no way to open a chat in {key!r}: one of {', '.join(sorted(recipes))}")
        self.recipe, self.other_ide, self._sleep = recipes[key], recipes[key]["other_ide"], sleep
        self._desktop, self._window = desktop, None
        self._opened = False

    def ready(self, root: Path) -> None:
        """Find the editor's window for this project, or say what to open."""
        if self._desktop is None:
            if sys.platform != "win32":
                raise pager.PagerError("opening chats by keyboard works on Windows only")
            from hive_planner.chat_opener_win import WinDesktop

            self._desktop = WinDesktop()
        self._window = self._desktop.find(self.recipe["exe"], Path(root).resolve().name)
        if self._window is None:
            raise pager.PagerError(f"open this project in {self.recipe['label']} first: no window of it names "
                                   f"{Path(root).resolve().name!r}")

    def check_stop(self) -> None:
        if self._desktop is not None and self._desktop.stop_asked():
            raise pager.PagerError("stopped: Esc was pressed")

    def open_chat(self, root: Path, line: str) -> None:
        if self._window is None:
            self.ready(root)
        if self._opened:  # an Esc since the last chat: `focus` forgets it, as it must for one from before the run
            self.check_stop()
        self._opened = True
        # the person's keyboard and mouse are held back while keys are sent, and only then (R143)
        with getattr(self._desktop, "locked", nullcontext)():
            self._type(line)

    def _type(self, line: str) -> None:
        desktop = self._desktop
        desktop.focus(self._window)
        for kind, value in self.recipe["steps"]:
            if kind == "pause":
                self._sleep(float(value))
                continue
            self.check_stop()
            if not desktop.has_focus(self._window):  # before every key: never type into another window
                raise pager.PagerError("stopped: another window came to the front while typing")
            if kind == "keys":
                desktop.press(value)
            else:
                desktop.paste(value.replace(PROMPT, line))
