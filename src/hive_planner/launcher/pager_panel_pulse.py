"""The `Orchestrator ping` part of the pager card (R146): pick the orchestrator and an interval, press Start.

The sending is `hive_planner.pager_pulse`; this file only holds the fields and shows what the timer said."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from hive_planner import pager, pager_pulse
from hive_planner.launcher import responsive
from hive_planner.launcher.theme import (
    COLORS,
    FONT,
    attach_hover_tooltip,
    primary_button,
    secondary_button,
)

EVERY_CHOICES = ["2m", "5m", "10m", "15m", "30m", "1h", "2h", "4h"]
DEFAULT_EVERY = "15m"
STATUS_MS = 1000


def choices_from(snap: dict) -> dict[str, tuple[str | None, str | None]]:
    """Label -> (slot, cluster) for each thing that can be pinged: a cluster through its gateway, or one agent."""
    out: dict[str, tuple[str | None, str | None]] = {}
    for cluster in snap.get("clusters", []):
        gateway = cluster.get("gateway")
        out[f"{cluster['name']}  (cluster, " + (f"gateway {gateway})" if gateway else "no gateway yet)")] = (
            None, cluster["name"])
    for agent in snap.get("agents", []):
        if agent["slot"] not in pager.RESERVED:
            out[f"{agent['slot']}  (agent)"] = (agent["slot"], None)
    return out


class PulseSection:
    def __init__(self, panel: object, body: tk.Misc) -> None:
        self.panel = panel  # for `root_of` and the section helpers
        self.runner: pager_pulse.Runner = panel.pulse_runner  # lives as long as the panel, not this card
        self.choices: dict[str, tuple[str | None, str | None]] = {}
        self.target = tk.StringVar(master=body, value="")
        self.every = tk.StringVar(master=body, value=DEFAULT_EVERY)
        self.status = tk.StringVar(master=body, value="")
        self._restored_for = ""

        panel._section(body, "Orchestrator ping",
                       "Pages the orchestrator a single dot on a timer, so it wakes and runs its next pass. "
                       "Nothing decides what is sent. Each ping wakes that chat and counts against the day's wakes.")
        row, label = panel._field_row(body, "Orchestrator")
        self.target_combo = ttk.Combobox(row, textvariable=self.target, state="readonly", width=40)
        self.target_combo.pack(side="left", padx=(0, 8))
        attach_hover_tooltip(self.target_combo, "A cluster is pinged through its gateway, the agent that takes its "
                                                "pages from outside. Set the gateway under Edit a cluster.")
        responsive.Flow(row, together=[(label, self.target_combo)])
        row, label = panel._field_row(body, "Every")
        self.every_combo = ttk.Combobox(row, textvariable=self.every, values=EVERY_CHOICES, width=8)
        self.every_combo.pack(side="left", padx=(0, 8))
        attach_hover_tooltip(self.every_combo, "From 2 minutes to 24 hours. Pick one or type it, such as 45m or 3h. "
                                               "Two minutes is the fastest, so other pages still reach it.")
        tk.Label(row, text="from 2m to 24h", font=FONT, bg=COLORS["card"], fg=COLORS["muted"]).pack(side="left")
        responsive.Flow(row, together=[(label, self.every_combo)])
        row, _ = panel._field_row(body, "")
        self.start_button = primary_button(
            row, "Start ping", self.on_start,
            tooltip="Send the orchestrator what the dot means, then a dot on every interval.")
        self.stop_button = secondary_button(
            row, "Stop ping", self.on_stop,
            tooltip="Stop and withdraw the ping that is waiting. It also stops when the app closes.")
        responsive.Flow(row)
        self.note = tk.Label(body, textvariable=self.status, font=FONT, bg=COLORS["card"], fg=COLORS["muted"],
                             anchor="w", justify="left", wraplength=640)
        self.note.pack(fill="x", padx=12, pady=(0, 8))
        responsive.wrap_to_width(self.note)
        self._sync()
        self._tick()

    # -- the fields ---------------------------------------------------------------------------------------

    def load(self, snap: dict) -> None:
        """Fill the picker from the snapshot, keeping the pick while it still exists. A project's last choice
        comes back once, when nothing is picked."""
        if not self.target_combo.winfo_exists():
            return
        previous = self.choices.get(self.target.get())  # what was picked, not its label: a label holds the gateway
        self.choices = choices_from(snap)
        self.target_combo.configure(values=list(self.choices))
        self.target.set(next((label for label, pick in self.choices.items() if pick == previous), "")
                        if previous is not None else "")
        root = snap.get("root", "")
        if not self.target.get() and root and self._restored_for != root:
            self._restored_for = root
            saved = pager_pulse.load_choice(Path(root))
            wanted = (saved.get("to"), saved.get("cluster"))
            self.target.set(next((label for label, pick in self.choices.items() if pick == wanted), ""))
            if isinstance(saved.get("every"), str) and saved["every"]:
                self.every.set(saved["every"])

    def reset(self) -> None:
        """Another project is shown: nothing picked in the last one carries over. A running ping is not touched."""
        self.target.set("")
        self.every.set(DEFAULT_EVERY)
        self._restored_for = ""

    # -- the buttons --------------------------------------------------------------------------------------

    def on_start(self) -> None:
        panel = self.panel
        root = panel.root_of()
        if root is None:
            messagebox.showwarning("Pager", "Link a project first (Projects tab).")
            return
        if panel._stale(root):
            return
        pick = self.choices.get(self.target.get())
        if pick is None:
            messagebox.showwarning("Pager", "Pick the orchestrator first.")
            return
        try:
            every = pager_pulse.parse_every(self.every.get())
            if not messagebox.askyesno(
                    "Pager", f"Ping {self.target.get().split('  (')[0]} every {self.every.get().strip()}?\n\n"
                             "Each ping wakes that chat and uses its tokens until you press Stop ping or close "
                             "the app."):
                return
            slot = self.runner.start(root, to=pick[0], cluster=pick[1], every=every)
        except (pager.PagerError, OSError) as exc:
            messagebox.showwarning("Pager", str(exc))
            return
        try:  # remembered for next time; failing to save never stops the ping
            pager_pulse.save_choice(root, {"to": pick[0], "cluster": pick[1], "every": self.every.get().strip()})
        except (pager.PagerError, OSError):
            pass
        self.status.set(f"Starting: pinging {slot}…")  # until the timer says its first line
        self._sync()

    def on_stop(self) -> None:
        self.runner.stop()
        self._sync()

    # -- what it says -------------------------------------------------------------------------------------

    def _sync(self) -> None:
        running = self.runner.running
        for button, on in ((self.start_button, not running), (self.stop_button, running)):
            if button.winfo_exists():
                button.state(["!disabled"] if on else ["disabled"])
                button.configure(cursor="hand2" if on else "")
        lines = self.runner.lines()
        if running and not lines:
            return  # "Starting…" stays until the timer says something
        if running:
            where = self.runner.root.name if self.runner.root else "the project"
            head = f"Running for {where}, every {pager_pulse.every_text(self.runner.every)}."
        else:
            head = "Stopped." if lines else "Not running."
        text = "\n".join([head, *lines])
        if self.status.get() != text:
            self.status.set(text)

    def _tick(self) -> None:
        """Read what the timer said; one chain per card, ended when the card is gone (a rebuilt tab starts its own)."""
        if not self.note.winfo_exists():
            return
        self._sync()
        self.note._root().after(STATUS_MS, self._tick)
