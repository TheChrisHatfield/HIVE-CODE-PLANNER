"""The "Please wait" window of Auto organization (R143).

It is a process of its own (`python -m hive_planner.org_notice`), fed one JSON line a change on stdin, so it works
from the launcher and from `org start` alike, and still says `Stopped` if Hive dies. It never takes keyboard focus.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Self

FROZEN_FLAG = "--hive-org-notice"  # the packaged app's way to be this window (see `frozen_entry`)
WORKING, DONE, STOPPED = "working", "done", "stopped"
FREE = "It's OK to use your keyboard and mouse now."
_ACCENTS = {WORKING: "warning", DONE: "primary", STOPPED: "error"}  # theme.COLORS keys: the launcher's own palette
_LOGO = 64  # px: the Hive Planner logo ring beside the title
_WIDTH = 480
_READY_S = 5.0
_MAX_TEXT = 500  # more would push the OK button off the screen


def _fit(text: str) -> str:
    """Cut in the middle: the end says it is OK to use the mouse, and must stay."""
    keep = (_MAX_TEXT - 5) // 2
    return text if len(text) <= _MAX_TEXT else f"{text[:keep]} … {text[-keep:]}"


def _command() -> list[str]:
    """This window's own process. The packaged app is no Python: `-m` would only open the app again."""
    if getattr(sys, "frozen", False):
        return [sys.executable, FROZEN_FLAG]
    return [sys.executable, "-m", "hive_planner.org_notice"]


def _pipe(stream, std_id: int, mode: str):
    """`stream`, or the pipe Windows handed this process when a windowed program was started with none set up."""
    if stream is not None or sys.platform != "win32":
        return stream
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    flags = os.O_RDONLY if mode == "r" else os.O_WRONLY
    return open(msvcrt.open_osfhandle(kernel32.GetStdHandle(std_id), flags), mode, encoding="ascii")


class Notice:
    """Hive's side. A window that cannot be shown never stops the run."""

    _last: subprocess.Popen | None = None  # the last run's window: its "it's OK" must not sit beside a new "wait"

    def __init__(self, command: list[str] | None = None) -> None:
        self.command = command or _command()
        self._child: subprocess.Popen | None = None
        self._ended = False

    def __enter__(self) -> Self:
        if Notice._last is not None:
            Notice._last.kill()  # nothing to do if the person closed it
        source = str(Path(__file__).resolve().parents[1])  # a checkout that is not installed finds itself
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [source, os.environ.get("PYTHONPATH")]))}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # `org start` is often an agent's command, whose tool ends the whole process tree when it returns: break
        # away from it where Windows allows, or `Complete` would vanish as soon as it was shown
        for extra in ((0x01000000,) if sys.platform == "win32" else ()) + (0,):
            try:
                self._child = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                               stderr=subprocess.DEVNULL, env=env, creationflags=flags | extra)
                break
            except OSError:
                continue
        if self._child is None:
            return self
        # wait until it is on screen: a window that appears during typing would take the keys
        reader = threading.Thread(target=self._child.stdout.readline, daemon=True)
        reader.start()
        reader.join(_READY_S)
        if reader.is_alive():
            self._child.kill()
            self._child = None
        Notice._last = self._child
        return self

    def show(self, state: str, title: str, text: str) -> None:
        if self._child is None:
            return
        self._ended = state != WORKING
        try:
            self._child.stdin.write((json.dumps({"state": state, "title": title, "text": _fit(text)}) + "\n").encode("ascii"))
            self._child.stdin.flush()
        except (OSError, ValueError):  # the window was closed
            self._child = None

    def __exit__(self, *exc: object) -> None:
        if not self._ended:  # an error nobody expected: never leave "Please wait" on the screen
            self.show(STOPPED, "Stopped", FREE)
        if self._child is not None:
            try:
                self._child.stdin.close()  # the window stays until the person closes it
            except OSError:
                pass


def _no_focus(window) -> None:
    """A click on the notice must not take the keys from the editor."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.GetParent.restype, user32.GetParent.argtypes = wintypes.HWND, [wintypes.HWND]
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    hwnd = user32.GetParent(window.winfo_id())
    user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | 0x08000000)  # WS_EX_NOACTIVATE


def _front() -> object:
    """The window in front now, and a way to give it the keys back."""
    if sys.platform != "win32":
        return lambda: None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype, user32.SetForegroundWindow.argtypes = wintypes.HWND, [wintypes.HWND]
    before = user32.GetForegroundWindow()
    return lambda: before and user32.SetForegroundWindow(before)


def main() -> None:
    import tkinter as tk

    source, answer = _pipe(sys.stdin, -10, "r"), _pipe(sys.stdout, -11, "w")
    inbox: queue.Queue = queue.Queue()

    def read() -> None:
        for line in source:
            inbox.put(line)
        inbox.put(None)

    from hive_planner.launcher.pager_panel import hexagon_points, ring_positions
    from hive_planner.launcher.theme import (
        COLORS,
        apply_app_icon,
        enable_windows_dpi_awareness,
    )

    def accent(name: str) -> str:
        return COLORS[_ACCENTS.get(name, _ACCENTS[STOPPED])]

    give_back = _front()  # showing the first window of a process takes the keys once
    enable_windows_dpi_awareness()  # as the launcher does: crisp, not stretched, on a scaled display
    window = tk.Tk()
    scale = max(1.0, window.winfo_fpixels("1i") / 96)  # pixel sizes grow with the text
    logo_px = int(_LOGO * scale)
    window.title("Hive Planner")
    window.configure(bg=COLORS["bg"])
    window.resizable(False, False)
    window.attributes("-topmost", True)
    apply_app_icon(window)
    # the launcher's look: warm page, white bordered card, the logo ring, a round-ended state bar, a green button
    card = tk.Frame(window, bg=COLORS["card"], highlightthickness=1, highlightbackground=COLORS["border"])
    card.pack(fill="both", expand=True, padx=16, pady=16)
    head = tk.Frame(card, bg=COLORS["card"])
    head.pack(fill="x", padx=24, pady=(22, 0))
    logo = tk.Canvas(head, width=logo_px, height=logo_px, bg=COLORS["card"], highlightthickness=0)
    logo.pack(side="left")
    hex_r = logo_px * 0.145 * 0.82  # the icon's own proportions (scripts/assets/build_icon.py)
    seats = [logo.create_polygon(hexagon_points(x, y, hex_r * 0.97), fill=COLORS["primary"], outline="")
             for x, y in ring_positions(6, logo_px / 2, logo_px / 2, hex_r)]
    brand = tk.Frame(head, bg=COLORS["card"])
    brand.pack(side="left", padx=(14, 0))
    tk.Label(brand, text="Hive Planner", font=("Segoe UI", 9, "bold"), bg=COLORS["card"], fg=COLORS["muted"]).pack(anchor="w")
    tk.Label(brand, text="Auto organization", font=("Segoe UI", 9), bg=COLORS["card"], fg=COLORS["muted"]).pack(anchor="w")
    bar = tk.Canvas(card, height=int(6 * scale), bg=COLORS["card"], highlightthickness=0)
    bar.pack(fill="x", padx=24, pady=(16, 0))
    bar.bind("<Configure>", lambda e: paint_bar())
    title = tk.Label(card, text="Please wait", font=("Segoe UI", 20, "bold"), bg=COLORS["card"], fg=COLORS["fg"])
    title.pack(padx=24, pady=(16, 6), anchor="w")
    text = tk.Label(card, text="Getting ready.", font=("Segoe UI", 11), bg=COLORS["card"], fg=COLORS["muted"],
                    wraplength=int((_WIDTH - 110) * scale), justify="left")
    text.pack(padx=24, pady=(0, 18), anchor="w")
    close = tk.Button(card, text="OK", width=12, font=("Segoe UI", 11, "bold"), command=window.destroy,
                      bg=COLORS["primary"], fg=COLORS["card"], activebackground=COLORS["primary_light"],
                      activeforeground=COLORS["card"], relief="flat", bd=0, cursor="hand2", pady=6)
    state = [WORKING]
    spin = [0]
    window.protocol("WM_DELETE_WINDOW", lambda: state[0] != WORKING and window.destroy())

    def paint_bar() -> None:
        """The state's colour as a round-ended line: amber while working, green when done, red when stopped."""
        bar.delete("all")
        thick = int(6 * scale)
        bar.create_line(thick / 2, thick / 2, max(thick, bar.winfo_width() - thick / 2), thick / 2, width=thick,
                        capstyle="round", fill=accent(state[0]))

    def turn() -> None:
        """While Hive works, one seat of the ring lights in turn: it is alive, not stuck."""
        if state[0] != WORKING:
            for seat in seats:
                logo.itemconfigure(seat, fill=COLORS["primary"])
            return
        for i, seat in enumerate(seats):
            logo.itemconfigure(seat, fill=COLORS["primary_light"] if i == spin[0] % 6 else COLORS["primary"])
        spin[0] += 1
        window.after(260, turn)

    def apply(new: str, heading: str, body: str) -> None:
        ended = state[0] == WORKING and new != WORKING
        state[0] = new
        paint_bar()
        title.configure(text=heading)
        text.configure(text=body)
        if ended:
            close.pack(padx=24, pady=(0, 22), anchor="w")
            if window.state() == "iconic":  # minimised: the all clear must be seen
                window.deiconify()
            window.bell()

    def poll() -> None:
        while not inbox.empty():
            line = inbox.get()
            if line is None:  # Hive is gone
                if state[0] == WORKING:
                    apply(STOPPED, "Stopped", f"Hive closed before it finished. {FREE}")
                return
            message = json.loads(line)
            apply(message["state"], message["title"], message["text"])
        window.after(100, poll)

    window.update_idletasks()
    width = max(int(_WIDTH * scale), window.winfo_reqwidth())
    window.minsize(width, 0)
    window.geometry(f"+{(window.winfo_screenwidth() - width) // 2}+{window.winfo_screenheight() // 4}")
    window.update()
    _no_focus(window)
    give_back()
    print("ready", file=answer, flush=True)
    threading.Thread(target=read, daemon=True).start()
    poll()
    turn()
    window.mainloop()


if __name__ == "__main__":
    main()
