"""Hold back the person's keyboard and mouse while Hive types (R143). Windows only.

Low-level hooks swallow real input and let injected keys, Hive's own, through. No administrator rights are needed
(`BlockInput` would need them). The ways out: Esc, Ctrl+Alt+Del (Windows never lets a hook see it), the time
limit, and the end of the process, which takes its hooks with it.
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from typing import Self

from hive_planner import pager

MAX_LOCK_S = 60.0  # one recipe takes seconds; this is for a run that hangs
KEYBOARD, MOUSE = 13, 14  # WH_KEYBOARD_LL, WH_MOUSE_LL
_VK_ESC = 0x1B
_WM_QUIT, _WM_TIMER = 0x0012, 0x0113
_KEY_UPS = (0x0101, 0x0105)
_BUTTON_DOWNS = {0x0201: 1, 0x0204: 2, 0x0207: 4, 0x020B: 5}  # message -> the button's virtual key
_BUTTON_UPS = {0x0202: 1, 0x0205: 2, 0x0208: 4, 0x020C: 5}
_KEY_INJECTED, _MOUSE_INJECTED = 0x10, 0x01


class _KeyEvent(ctypes.Structure):
    _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_void_p)]


class _MouseEvent(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_void_p)]


class InputLock:
    """`with InputLock():` locks for the length of the block. `esc_pressed` says the person asked to stop."""

    def __init__(self, max_s: float = MAX_LOCK_S) -> None:
        self.max_s, self.esc_pressed, self.released = max_s, False, False
        self._ready, self._thread, self._thread_id, self._error = threading.Event(), None, 0, ""
        self.held_before: set[int] = set()  # keys and buttons already down when the lock was set

    def swallows(self, kind: int, message: int, flags: int, vk: int = 0) -> bool:
        """Whether this event is kept from the programs. The release of a key or button that was down before the lock
        passes, or it would stay held. Any other release is kept: a Ctrl tapped during Hive's Ctrl+V would let
        Hive's own Ctrl go."""
        if self.released:
            return False
        if kind == KEYBOARD:
            if flags & _KEY_INJECTED:
                return False
            if message in _KEY_UPS:
                return not self._let_go(vk)
            if vk == _VK_ESC:  # kept from the editor, where Esc would cut off a reply; everything else is freed
                self.esc_pressed = self.released = True
            return True
        if flags & _MOUSE_INJECTED:
            return False
        if message in _BUTTON_UPS:
            return not self._let_go(_BUTTON_UPS[message])
        return True

    def _let_go(self, vk: int) -> bool:
        """Whether this release is of something held since before the lock; it is let through once."""
        if vk not in self.held_before:
            return False
        self.held_before.discard(vk)
        return True

    def __enter__(self) -> Self:
        self._thread = threading.Thread(target=self._hold, daemon=True)
        self._thread.start()
        if not self._ready.wait(5) or self._error:
            self.__exit__()
            raise pager.PagerError(f"could not lock the keyboard and mouse ({self._error or 'no answer'})")
        return self

    def __exit__(self, *exc: object) -> None:
        self.released = True  # before the message: input is free even if the thread is slow to unhook
        if self._thread is not None:
            if self._thread_id:
                ctypes.WinDLL("user32").PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
            self._thread.join(2)

    def _hold(self) -> None:
        """The hooks live on this thread: Windows calls them through its message queue."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        proc_type = ctypes.WINFUNCTYPE(wintypes.LPARAM, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.restype = wintypes.LPARAM
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc_type, wintypes.HINSTANCE, wintypes.DWORD]
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        def hook(kind: int, event_type: type) -> object:
            def call(code, wparam, lparam):
                if code == 0:
                    event = ctypes.cast(lparam, ctypes.POINTER(event_type)).contents
                    if self.swallows(kind, wparam, event.flags, getattr(event, "vk", 0)):
                        return 1
                return user32.CallNextHookEx(None, code, wparam, lparam)

            return proc_type(call)

        hooks, timer = [], 0
        message = wintypes.MSG()
        try:
            user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)  # make the queue before anyone posts to it
            self._thread_id = kernel32.GetCurrentThreadId()
            module = kernel32.GetModuleHandleW(None)
            calls = [(KEYBOARD, hook(KEYBOARD, _KeyEvent)), (MOUSE, hook(MOUSE, _MouseEvent))]
            for kind, call in calls:
                handle = user32.SetWindowsHookExW(kind, call, module, 0)
                if not handle:
                    self._error = f"Windows error {ctypes.get_last_error()}"
                    return
                hooks.append(handle)
            # 1-6 are the mouse buttons; 6 is the second side button, which shares the first one's message
            self.held_before = {vk for vk in range(1, 255) if user32.GetAsyncKeyState(vk) & 0x8000}
            if 6 in self.held_before:
                self.held_before.add(5)
            timer = user32.SetTimer(None, 0, int(self.max_s * 1000), None)
            self._ready.set()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == _WM_TIMER:
                    break
        except OSError as exc:
            self._error = str(exc)
        finally:
            self.released = True
            if timer:
                user32.KillTimer(None, timer)
            for handle in hooks:
                user32.UnhookWindowsHookEx(handle)
            self._ready.set()
