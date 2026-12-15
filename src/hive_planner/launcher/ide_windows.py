"""The IDE windows open right now, and which of them show a given project.

Works for every IDE in `ide_projects.EDITORS`: a window belongs to an IDE by the program that owns it, not by
its title. The title is only used to tell which project the window shows. Windows only; elsewhere the list is
empty and Controls offers the installed IDEs without saying which one has the project open.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from hive_planner.launcher.ide_projects import EDITORS, SOLUTION_SUFFIXES, editor_for_program


@dataclass(frozen=True)
class IdeWindow:
    key: str  # an `ide_projects.Editor` key
    title: str
    handle: int = 0


_SEPARATORS = re.compile(r"(\s+[-–—|]\s+)")
_SUFFIXES = re.compile(
    r"\s*(\((workspace|project|solution|running|debugging|administrator|unregistered)\)|\[administrator\])\s*$", re.I)
_APPS = {editor.name.casefold() for editor in EDITORS} | {"visual studio code", "microsoft visual studio"}
_EDITIONS = {"insiders", "preview", "community"}


def title_parts(title: str) -> set[str]:
    """Everything in a window title that could be a project name, lower case.

    Editors write "file - folder - App", "folder — file", "project – file", "Solution - Microsoft Visual
    Studio" or "file (folder) - Sublime Text". A folder name may hold " - " itself, so every run of neighbouring
    pieces counts. The app's own name at the end does not: a folder called "Cursor" is not every window."""
    text = (title or "").strip().lstrip("●*• ").strip()
    text = _SUFFIXES.sub("", text)
    split = _SEPARATORS.split(text)  # piece, separator, piece, ...
    while len(split) > 1 and split[-1].casefold() in _EDITIONS:
        del split[-2:]
    if split[-1].casefold() in _APPS:
        del split[-2:]
    parts: set[str] = set()
    for start in range(0, len(split), 2):
        for end in range(start + 1, len(split) + 1, 2):
            span = "".join(split[start:end]).strip()
            # both as written and without "(Workspace)" and the like: a folder may be named that way
            for name in (span, _SUFFIXES.sub("", span).strip()):
                if name:
                    parts.add(name.casefold())
            inner = re.search(r"\(([^()]+)\)$", span)
            if inner:
                parts.add(inner.group(1).strip().casefold())
    return parts


def project_names(project: Path) -> set[str]:
    """What an IDE may call this project in its title, lower case."""
    project = Path(project)
    names = {project.name, project.stem if project.is_file() else project.name}
    if project.is_dir():
        try:
            names.update(p.stem for p in project.iterdir()
                         if p.suffix.lower() in (*SOLUTION_SUFFIXES, ".code-workspace", ".sublime-project"))
            # JetBrains IDEs show the name kept here when it differs from the folder's
            names.add((project / ".idea" / ".name").read_text(encoding="utf-8").strip())
        except (OSError, UnicodeError):
            pass
    return {name.casefold() for name in names if name}


def windows_showing(project: Path, windows: list[IdeWindow]) -> list[IdeWindow]:
    """The windows whose title names this project, front-most first."""
    names = project_names(project)
    return [window for window in windows if names.intersection(title_parts(window.title))]


def _program_of(pid: int) -> str:
    """The program file a process runs, or "" when Windows will not say."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        return buf.value if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ""
    finally:
        kernel32.CloseHandle(handle)


def open_windows() -> list[IdeWindow]:
    """Visible IDE windows, front-most first."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    found: list[IdeWindow] = []
    keys: dict[int, str] = {}  # process id -> editor key; one editor process owns several windows

    def _each(hwnd, _lparam) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in keys:
            program = _program_of(pid.value)
            keys[pid.value] = editor_for_program(program) if program else ""
        if not keys[pid.value]:
            return True
        # asked only of editor windows: for a window of this program it would message its own thread
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value.strip():
            found.append(IdeWindow(keys[pid.value], buf.value.strip(), int(hwnd or 0)))
        return True

    user32.EnumWindows(callback_type(_each), 0)
    return found


def focus(window: IdeWindow) -> bool:
    """Bring a window to the front. False when Windows would not."""
    if sys.platform != "win32" or not window.handle:
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for name in ("IsWindow", "IsIconic", "SetForegroundWindow"):
        getattr(user32, name).argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    if not user32.IsWindow(window.handle):
        return False
    if user32.IsIconic(window.handle):
        user32.ShowWindow(window.handle, 9)  # SW_RESTORE; a maximised window is left as it is
    return bool(user32.SetForegroundWindow(window.handle))
