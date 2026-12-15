"""The `Auto organization` part of the pager card (R140): counts and roles in, a seated team out."""

from __future__ import annotations

import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from hive_planner import chat_opener, org_notice, pager, pager_org
from hive_planner.launcher import responsive
from hive_planner.launcher.theme import (
    COLORS,
    ENTRY_LOOK,
    FONT,
    attach_hover_tooltip,
    primary_button,
    secondary_button,
)

_POLL_MS = 300


def roles_text(roles: list[pager_org.Role]) -> str:
    return "\n".join(f"{r.name}: {r.job}" for r in roles)


def roles_from(text: str, known: list[pager_org.Role]) -> list[pager_org.Role]:
    """One `name: job` a line, as typed in the box. What a role may write stays from the document."""
    writes = {r.name: r.writes for r in known}
    roles = []
    for line in text.splitlines():
        name, _, job = line.partition(":")
        written, name = name.strip(), pager_org.role_name(name.strip())
        if written and not name:  # never drop a line the person typed without saying so
            raise pager.PagerError(f"the role {written!r} needs a name in the letters a to z")
        if name:
            roles.append(pager_org.Role(name, job.strip(), writes.get(name, "")))
    return roles


class OrgSection:
    def __init__(self, panel: object, body: tk.Misc) -> None:
        self.panel = panel  # for `root_of` and the section helpers
        self.document: str | None = None
        self.known = pager_org.default_roles()
        self.running = False
        self._said: list[str] = []
        self._result: dict | None = None
        recipes = self._recipes()
        self.editors: dict[str, str] = {}
        for key, r in recipes.items():  # two recipes of one label must both stay choosable
            self.editors[f"{r['label']} ({key})" if r["label"] in self.editors else r["label"]] = key
        self.editor = tk.StringVar(master=body, value=next(iter(self.editors)))
        self.agents = tk.StringVar(master=body, value="5")
        self.squads = tk.StringVar(master=body, value="0")
        self.council = tk.BooleanVar(master=body, value=False)
        self.team = tk.StringVar(master=body, value="")  # blank: the repo's folder name
        self.status = tk.StringVar(master=body, value="")
        self.doc_name = tk.StringVar(master=body, value="none: the standard roles")

        panel._section(body, "Auto organization",
                       "Opens one chat per agent in your editor, each joined to the pager with its role. Open this "
                       "project there first. An agent already joined under a role's name is left as it is.")
        row, _ = panel._field_row(body, "Editor")
        ttk.Combobox(row, textvariable=self.editor, values=list(self.editors), state="readonly",
                     width=24).pack(side="left")
        row, _ = panel._field_row(body, "Instructions")
        secondary_button(row, "Choose document…", self.on_document,
                         tooltip="A Markdown file. Its role table fills the roles below, and every agent gets it.")
        tk.Label(row, textvariable=self.doc_name, font=FONT, bg=COLORS["card"], fg=COLORS["muted"]).pack(
            side="left", padx=8)
        responsive.Flow(row)
        row, _ = panel._field_row(body, "Roles")
        self.roles_box = tk.Text(row, height=8, width=56, font=FONT, wrap="word", **ENTRY_LOOK)
        self.roles_box.pack(side="left", fill="x", expand=True)
        self.roles_box.insert("1.0", roles_text(self.known))
        attach_hover_tooltip(self.roles_box, "One `name: job` a line. `worker` is repeated to fill the seats left.")
        for label, variable, start, low, high, tip in (
                ("Agents in all", self.agents, "5", 2, pager_org.MAX_AGENTS, "The orchestrator included."),
                ("Small clusters", self.squads, "0", 0, 8, "Split the workers into this many groups.")):
            row, _ = panel._field_row(body, label)
            box = tk.Spinbox(row, from_=low, to=high, textvariable=variable, width=5, font=FONT, **ENTRY_LOOK)
            box.pack(side="left")
            variable.set(start)  # a new Spinbox overwrites its variable with `from`
            attach_hover_tooltip(box, tip)
        row, _ = panel._field_row(body, "Team name")
        tk.Entry(row, textvariable=self.team, width=16, font=FONT, **ENTRY_LOOK).pack(side="left", padx=(0, 8))
        tk.Checkbutton(row, text="Council cluster", variable=self.council, font=FONT, bg=COLORS["card"],
                       fg=COLORS["fg"], activebackground=COLORS["card"]).pack(side="left")
        tk.Label(row, text="blank = the repo's name", font=FONT, bg=COLORS["card"], fg=COLORS["muted"]).pack(
            side="left", padx=8)
        responsive.Flow(row)
        row, _ = panel._field_row(body, "")
        self.start_button = primary_button(row, "Create team", self.on_start,
                                           tooltip="Seat the team and open its chats. Esc stops it.")
        secondary_button(row, "Preview", self.on_preview, tooltip="List the seats and clusters; nothing is changed.")
        responsive.Flow(row)
        note = tk.Label(body, textvariable=self.status, font=FONT, bg=COLORS["card"], fg=COLORS["muted"],
                        anchor="w", justify="left", wraplength=640)
        note.pack(fill="x", padx=12, pady=(0, 8))
        responsive.wrap_to_width(note)

    def _recipes(self) -> dict:
        try:
            return chat_opener.load_recipes()
        except pager.PagerError as exc:
            messagebox.showwarning("Pager", f"{exc}\n\nThe built-in editors are used.")
            return dict(chat_opener.RECIPES)

    def reset(self) -> None:
        """Another project is shown: its team does not get this one's document or roles."""
        self.document, self.known = None, pager_org.default_roles()
        self.doc_name.set("none: the standard roles")
        self.roles_box.delete("1.0", "end")
        self.roles_box.insert("1.0", roles_text(self.known))
        self.team.set("")
        if not self.running:
            self.status.set("")

    def on_document(self) -> None:
        source = filedialog.askopenfilename(title="Team instructions", filetypes=[("Markdown", "*.md *.markdown")])
        if not source:
            return
        try:
            skipped: list[str] = []
            found = pager_org.parse_roles(Path(source).read_text(encoding="utf-8-sig"), skipped)
        except (OSError, UnicodeError) as exc:
            messagebox.showwarning("Pager", f"Cannot read that file: {exc}")
            return
        self.document = source
        self.doc_name.set(Path(source).name + ("" if found else " (no role table: the roles below are kept)"))
        if found:
            self.known = found
            self.roles_box.delete("1.0", "end")
            self.roles_box.insert("1.0", roles_text(found))
        if skipped:
            messagebox.showwarning("Pager", "These role rows were not used: " + ", ".join(skipped))

    def plan(self) -> pager_org.Plan | None:
        try:
            roles = roles_from(self.roles_box.get("1.0", "end"), self.known) or None
            return pager_org.build_plan(int(self.agents.get()), squads=int(self.squads.get()), roles=roles,
                                        name=pager_org.team_name(self.team.get(), self.panel.root_of(), roles),
                                        council=self.council.get(), root=self.panel.root_of())
        except (ValueError, pager.PagerError) as exc:  # a count that is not a number, or a plan that cannot be made
            messagebox.showwarning("Pager", str(exc) if isinstance(exc, pager.PagerError)
                                   else "The two counts must be whole numbers.")
            return None

    def describe(self, plan: pager_org.Plan) -> str:
        lines = [f"{len(plan.seats)} agents: " + ", ".join(f"{s.name.title()} ({s.slot})" if s.name else s.slot for s in plan.seats)]
        lines += [f"{name}: {', '.join(members)}" for name, members in plan.clusters.items()]
        lines.append("Chat tabs: " + ", ".join(pager_org.tab_name(s) for s in plan.seats))
        return "\n".join(lines + plan.notes)

    def on_preview(self) -> None:
        plan = self.plan()
        if plan:
            self.status.set(self.describe(plan))

    def on_start(self) -> None:
        root = self.panel.root_of()
        if root is None:
            messagebox.showwarning("Pager", "Link a project first (Projects tab).")
            return
        if self.panel._stale(root):
            return
        plan = None if self.running else self.plan()
        if plan is None:
            return
        editor, document = self.editor.get(), self.document
        try:
            kept = pager_org.reused(root, plan)
        except pager.PagerError as exc:  # a config that cannot be read
            messagebox.showwarning("Pager", str(exc))
            return
        given = Path(document).name if document else "none"
        if not messagebox.askyesno(
                "Pager", f"Project: {root.name}\nDocument sent to every agent: {given}\n\n{self.describe(plan)}"
                         f"{chr(10) + kept if kept else ''}\n\nHive will now type into {editor} to open a chat for each agent "
                         "not yet joined. Each chat uses that editor's account.\n\nYour keyboard and mouse are locked "
                         "while Hive types, and a window says when it is complete. It uses the clipboard (copied text is "
                         "put back, a copied picture or file is not). Press Esc to stop.\n\nStart?"):
            return
        self.run(lambda report: pager_org.start(root, plan, chat_opener.Opener(self.editors[editor]),
                                                document=document, report=report, notice=org_notice.Notice), root)

    def run(self, work: Callable[[Callable[[str], None]], dict], root: Path) -> None:
        self._root = root
        self.running, self._result = True, None
        self._said.clear()  # the last run's words are not this one's
        self.start_button.configure(state="disabled")
        self.status.set("Starting…")

        def go() -> None:
            try:
                self._result = work(self._said.append)
            except (pager.PagerError, OSError) as exc:
                self._result = {"ok": False, "error": str(exc)}
            except Exception as exc:  # noqa: BLE001 — shown in the card, never raised into Tk
                self._result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        threading.Thread(target=go, daemon=True).start()
        self._poll()

    def _poll(self) -> None:
        """The worker thread never touches Tk: its words are picked up here."""
        if not self.start_button.winfo_exists():
            return
        if self._said:
            self.status.set(self._said[-1])
        if self._result is None:
            self.start_button._root().after(_POLL_MS, self._poll)
            return
        self.running = False
        self.start_button.configure(state="normal")
        said = ("The team is ready. Give the orchestrator its goal in its chat." if self._result["ok"]
                else self._result["error"])
        if self.panel.root_of() != self._root:  # another project is shown now: say whose team this was
            said = f"{self._root.name}: {said}"
        self.status.set(said)
        if not self._result["ok"]:  # the line under the buttons is easy to miss: say it where it cannot be
            messagebox.showwarning("Pager", said)
        self.panel.refresh(force=True)
