"""A small window beside the pager's Refresh and Messages buttons: every linked workspace in one list, so a
person running several repos (each with its own clusters) can flip the active one and open its Messages.

`rows` is the pure part (no Tk). `WorkspaceSwitcher` is the window; the launcher owns what "active" means."""

from __future__ import annotations

import os
import tkinter as tk
from collections.abc import Callable
from pathlib import Path

from hive_planner.launcher.theme import (
    COLORS,
    FONT,
    FONT_BOLD,
    FONT_SECTION,
    apply_app_icon,
    primary_button,
    secondary_button,
)

PAGER_GREEN = "#047857"
LIST_ROWS = 6  # lines of the list shown at once; a longer list scrolls


def _same(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def rows(entries: list[tuple[str, Path | None]], active: Path | None) -> list[dict]:
    """One row per distinct workspace. `entries` is (what the launcher stores, the folder it means or None),
    in the order shown; a folder listed twice shows once. `active` marks the one the pager follows."""
    out: list[dict] = []
    for entry, folder in entries:
        if folder is None or any(_same(r["folder"], folder) for r in out):
            continue
        out.append({"entry": entry, "folder": folder, "name": folder.name or str(folder),
                    "active": active is not None and _same(folder, active), "exists": folder.is_dir()})
    return out


def describe(folder: Path) -> str:
    """'3 clusters · 5 agents' for a workspace that uses the pager; why not otherwise. Cheap: config only."""
    from hive_planner import pager

    if not folder.is_dir():
        return "folder is gone"
    if not (folder / pager.CONFIG_NAME).is_file():
        return "no pager here"
    try:
        config = pager.load_config(folder)
    except (pager.PagerError, OSError) as exc:
        return f"unreadable: {exc}"[:60]
    return f"{len(config['clusters'])} clusters"


class WorkspaceSwitcher:
    """One window per launcher. `toggle` opens it, or closes it when it is already open. It shows one
    workspace in a card (tap the arrows or scroll the wheel to move through them) and all of them in a list
    below it (click one); either way, Set active makes the one on the card the active workspace."""

    def __init__(self, master: tk.Misc, entries: Callable[[], list[tuple[str, Path | None]]],
                 active: Callable[[], Path | None], make_active: Callable[[str], object],
                 open_messages: Callable[[Path], object], reset: Callable[[], str]) -> None:
        self.master, self._entries, self._active = master, entries, active
        self._make_active, self._open_messages, self._reset = make_active, open_messages, reset
        self.win: tk.Toplevel | None = None
        self._body: tk.Frame | None = None
        self._note = tk.StringVar(value="")
        self.index = 0
        self._shown: list[dict] = []

    def is_open(self) -> bool:
        return self.win is not None and bool(self.win.winfo_exists())

    def toggle(self, anchor: tk.Misc | None = None) -> bool:
        """Open the window under `anchor`, or close it. Returns True when it is open afterwards."""
        if self.is_open():
            self.win.destroy()
            self.win = None
            return False
        win = self.win = tk.Toplevel(self.master)
        win.title("Pager workspaces")
        win.configure(bg=COLORS["card"])
        win.minsize(380, 300)
        try:
            apply_app_icon(win)
        except tk.TclError:
            pass
        tk.Label(win, text="Workspaces", font=FONT_SECTION, bg=COLORS["card"], fg=COLORS["fg"],
                 anchor="w").pack(fill="x", padx=12, pady=(10, 0))
        tk.Label(win, text="Tap the arrows, scroll, or click a line to land on a repo, then press Set active.",
                 font=FONT, bg=COLORS["card"], fg=COLORS["muted"], anchor="w", justify="left",
                 wraplength=360).pack(fill="x", padx=12)
        self._body = tk.Frame(win, bg=COLORS["card"])
        self._body.pack(fill="both", expand=True, padx=12, pady=8)
        foot = tk.Frame(win, bg=COLORS["card"])
        foot.pack(fill="x", padx=12, pady=(0, 10))
        secondary_button(foot, "Reset", self.on_reset,
                         tooltip="Take added pager blocks off the page when their folder is gone or is the active "
                                 "workspace, then read every workspace again.")
        secondary_button(foot, "Close", lambda: self.toggle())
        tk.Label(foot, textvariable=self._note, font=FONT, bg=COLORS["card"], fg=COLORS["muted"]).pack(side="left")
        win.bind("<MouseWheel>", self._on_wheel)  # Windows and macOS
        win.bind("<Button-4>", lambda e: self.step(-1))  # X11
        win.bind("<Button-5>", lambda e: self.step(1))
        win.bind("<Left>", lambda e: self.step(-1))
        win.bind("<Right>", lambda e: self.step(1))
        if anchor is not None:
            try:
                win.geometry(f"+{anchor.winfo_rootx()}+{anchor.winfo_rooty() + anchor.winfo_height() + 4}")
            except tk.TclError:
                pass
        self._shown = rows(self._entries(), self._active())
        self.index = next((i for i, r in enumerate(self._shown) if r["active"]), 0)
        self.render()
        return True

    def _on_wheel(self, event: tk.Event) -> None:
        self.step(-1 if event.delta > 0 else 1)

    def step(self, delta: int) -> None:
        """Move to the next (or previous) workspace, wrapping round at either end."""
        if len(self._shown) > 1:
            self.index = (self.index + delta) % len(self._shown)
            self.render()

    def render(self) -> None:
        """Draw the workspace at `index`, from what the launcher holds now."""
        if not self.is_open() or self._body is None:
            return
        picked = self._shown[self.index]["entry"] if self._shown else None
        self._shown = rows(self._entries(), self._active())
        if picked is not None:  # the list may have changed under us: stay on the same workspace
            self.index = next((i for i, r in enumerate(self._shown) if r["entry"] == picked), self.index)
        self.index = min(self.index, max(0, len(self._shown) - 1))
        for child in self._body.winfo_children():
            child.destroy()
        if not self._shown:
            tk.Label(self._body, text="No workspace is linked. Open Projects and link one.", font=FONT,
                     bg=COLORS["card"], fg=COLORS["muted"]).pack(anchor="w")
            return
        row = self._shown[self.index]
        nav = tk.Frame(self._body, bg=COLORS["card"])
        nav.pack(fill="x")
        secondary_button(nav, "‹", lambda: self.step(-1), tooltip="Previous workspace (or scroll up).")
        middle = tk.Frame(nav, bg=COLORS["card"])
        middle.pack(side="left", fill="x", expand=True, padx=8)
        tk.Label(middle, text=row["name"], font=FONT_SECTION, bg=COLORS["card"], fg=COLORS["fg"]).pack()
        tk.Label(middle, text=describe(row["folder"]), font=FONT, bg=COLORS["card"], fg=COLORS["muted"]).pack()
        tk.Label(middle, text=str(row["folder"]), font=FONT, bg=COLORS["card"], fg=COLORS["muted"],
                 wraplength=240).pack()
        secondary_button(nav, "›", lambda: self.step(1), tooltip="Next workspace (or scroll down).")
        dots = "  ".join("●" if i == self.index else "○" for i in range(len(self._shown)))
        tk.Label(self._body, text=dots, font=FONT, bg=COLORS["card"], fg=COLORS["muted"]).pack(pady=(8, 2))
        tk.Label(self._body, text=f"{self.index + 1} of {len(self._shown)}", font=FONT, bg=COLORS["card"],
                 fg=COLORS["muted"]).pack()
        acts = tk.Frame(self._body, bg=COLORS["card"])
        acts.pack(pady=(8, 0))
        if row["active"]:
            tk.Label(acts, text="● Active", font=FONT_BOLD, bg=COLORS["card"], fg=PAGER_GREEN).pack(side="left",
                                                                                                    padx=6)
        elif row["exists"]:
            primary_button(acts, "Set active", lambda: self.on_make_active(row))
        if row["exists"]:
            secondary_button(acts, "Messages…", lambda: self._open_messages(row["folder"]))
        # the same choice as a list: click a line to pick it. Tall lists scroll inside LIST_ROWS lines, so the
        # window and its footer always fit on a small screen; the picked line is kept in view.
        shell = tk.Frame(self._body, bg=COLORS["card"])
        shell.pack(fill="x", pady=(10, 0))
        canvas = tk.Canvas(shell, bg=COLORS["card"], highlightthickness=0, height=1)
        listing = tk.Frame(canvas, bg=COLORS["card"])
        canvas.create_window(0, 0, window=listing, anchor="nw", tags="inner")
        canvas.pack(side="left", fill="x", expand=True)
        for i, other in enumerate(self._shown):
            here = i == self.index
            mark = "●" if other["active"] else "○"
            line = tk.Label(listing, text=f"{mark}  {other['name']}" + ("  (active)" if other["active"] else ""),
                            font=FONT_BOLD if here else FONT, anchor="w", cursor="hand2", padx=6, pady=2,
                            bg=COLORS["border"] if here else COLORS["card"],
                            fg=PAGER_GREEN if other["active"] else COLORS["fg"])
            line.pack(fill="x")
            line.bind("<Button-1>", lambda e, n=i: self.pick(n))
            if here:
                picked_line = line
        listing.update_idletasks()
        line_h = max(1, listing.winfo_reqheight() // len(self._shown))
        total_h = listing.winfo_reqheight()
        canvas.configure(height=min(total_h, line_h * LIST_ROWS), scrollregion=(0, 0, 1, total_h))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure("inner", width=e.width))
        if total_h > line_h * LIST_ROWS:  # keep the picked line inside the visible band
            canvas.yview_moveto(max(0.0, (picked_line.winfo_y() - line_h * (LIST_ROWS // 2)) / total_h))

    def pick(self, index: int) -> None:
        """Land on one workspace (a click in the list)."""
        if 0 <= index < len(self._shown):
            self.index = index
            self.render()

    def on_make_active(self, row: dict) -> None:
        self._make_active(row["entry"])
        self.render()

    def on_reset(self) -> None:
        self._note.set(self._reset())
        self.render()
