"""The Windows side of `chat_opener`: find a window, bring it forward, press keys, paste (R140)."""

from __future__ import annotations

import ctypes
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes

from hive_planner import pager
from hive_planner.chat_opener import title_rank
from hive_planner.input_lock import InputLock

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "enter": 0x0D, "esc": 0x1B, "tab": 0x09,
      "space": 0x20, "/": 0xBF, "?": 0xBF, **{f"f{i}": 0x6F + i for i in range(1, 13)}}
_KEYUP = 0x0002
_UNUSED_KEY = 0xE8  # no program acts on it; pressed under Alt, it keeps Alt from opening the menu bar
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetClipboardData.restype = wintypes.HANDLE
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]


def key_codes(combo: str) -> list[int]:
    codes = []
    for part in combo.lower().split("+"):
        if part in VK:
            codes.append(VK[part])
        elif len(part) == 1 and part.isalnum():
            codes.append(ord(part.upper()))
        else:
            raise pager.PagerError(f"unknown key {part!r} in {combo!r}")
    return codes


def _exe_of(hwnd) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buffer, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return os.path.basename(buffer.value).lower()
    finally:
        kernel32.CloseHandle(handle)


class WinDesktop:
    _lock: InputLock | None = None
    _esc = False  # an Esc the lock kept back, which Windows' own key state never sees

    @contextmanager
    def locked(self) -> Iterator[None]:
        with InputLock() as lock:
            self._lock = lock
            try:
                yield
            finally:
                self._esc = self._esc or lock.esc_pressed
                self._lock = None

    def find(self, exes: list[str], project: str):
        """The first visible window of one of `exes` whose title names the project folder."""
        wanted, found = {e.lower() for e in exes}, []

        def visit(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                rank = title_rank(title.value, project)
                if rank and _exe_of(hwnd) in wanted:
                    found.append((rank, hwnd))
            return True

        user32.EnumWindows(_ENUM(visit), 0)
        return max(found, key=lambda pair: pair[0])[1] if found else None  # the first of the best rank

    def focus(self, hwnd) -> None:
        user32.GetAsyncKeyState(VK["esc"])  # forget an Esc pressed before the run
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        # Windows lets a background process move focus only just after a key event, so one is made. Never Esc:
        # the chat opened before this one is in front, and Esc there would cut off its reply.
        for key, flags in ((VK["alt"], 0), (_UNUSED_KEY, 0), (_UNUSED_KEY, _KEYUP), (VK["alt"], _KEYUP)):
            user32.keybd_event(key, 0, flags, 0)
        user32.SetForegroundWindow(hwnd)
        for _ in range(20):
            if self.has_focus(hwnd):
                return
            time.sleep(0.1)
        raise pager.PagerError("could not bring the editor's window to the front: click it, then press again")

    def has_focus(self, hwnd) -> bool:
        return user32.GetForegroundWindow() == hwnd

    def stop_asked(self) -> bool:
        held_back = self._esc or (self._lock is not None and self._lock.esc_pressed)
        return held_back or bool(user32.GetAsyncKeyState(VK["esc"]) & 0x8001)

    def press(self, combo: str) -> None:
        codes = key_codes(combo)
        for _ in range(50):  # a modifier the person still holds would change what is typed
            if not any(user32.GetAsyncKeyState(VK[m]) & 0x8000 for m in ("ctrl", "shift", "alt", "win")):
                break
            time.sleep(0.1)
        else:
            raise pager.PagerError("stopped: let go of Ctrl, Shift, Alt and the Windows key, then press again")
        for code in codes:
            user32.keybd_event(code, 0, 0, 0)
        for code in reversed(codes):
            user32.keybd_event(code, 0, _KEYUP, 0)
        time.sleep(0.05)

    def paste(self, text: str) -> None:
        before = _get_clipboard()
        _set_clipboard(text)
        try:
            self.press("ctrl+v")
            time.sleep(0.3)  # the editor reads the clipboard after the key, not during it
        finally:
            if before is not None:
                _set_clipboard(before)


def _open_clipboard() -> None:
    for _ in range(20):
        if user32.OpenClipboard(None):
            return
        time.sleep(0.05)
    raise pager.PagerError("the clipboard is held by another program")


def _get_clipboard() -> str | None:
    _open_clipboard()
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return None  # empty, or not text: there is nothing this can put back
        pointer = kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(pointer) if pointer else None
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _set_clipboard(text: str) -> None:
    data = text.encode("utf-16-le") + b"\0\0"
    _open_clipboard()
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        pointer = kernel32.GlobalLock(handle) if handle else None
        if not pointer:
            raise pager.PagerError("could not write the clipboard")
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
            raise pager.PagerError("could not write the clipboard")
    finally:
        user32.CloseClipboard()
