"""The Controls tab's loop blocks (controls-cards): one block per loop, each with its own drop-downs and Run.

Widgets only. What each loop does is in `controls_cards`; delivery to the IDE chat is the same
`execute_controls` path the earlier Execute button used.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from hive_planner import agnostic_loop, pager, pager_onboard
from hive_planner.config import RepoPaths
from hive_planner.spec_drift import retired_features, visible_features
from hive_planner.launcher import controls_cards as cards
from hive_planner.launcher import controls_dialogs as dialogs
from hive_planner.launcher import ide_targets, ide_windows, responsive
from hive_planner.launcher.chat_target import EXECUTE_PHRASES, execute_controls
from hive_planner.launcher.claude_chat_delivery import ClaudeChatTarget, other_agents
from hive_planner.launcher.ide_projects import editor_name
from hive_planner.launcher.theme import (
    COLORS,
    FONT,
    FONT_BOLD,
    FONT_SECTION,
    card,
    pill_style,
    touch_mode,
)

REFRESH_MS = 3000
KEY_PAD = (16, 14)  # keys are at least 44 px high (R12), 56 px in touch mode
TOUCH_KEY_PAD = (20, 20)
ARROW_PAD = (10, 14)
TOUCH_ARROW_PAD = (16, 20)
CHOOSE_FOLDER = "Choose folder…"
ADD_STEP = "+ Add step"
OWN_STEP = "My own step…"
DELETE_STEP = "Delete my own step…"
CHOOSE_SAVED = "Choose a saved one"
NEEDS_CHAT = "Pick a chat under Send loops to, above the loops, then press Run."
NEXT_LABELS = {"handoff": "Write instructions", "check": "Run checks", "commit": "Commit"}


def _frame(parent: tk.Misc) -> tk.Frame:
    frame = tk.Frame(parent, bg=COLORS["card"])
    frame._hive_surface = COLORS["card"]  # type: ignore[attr-defined]  # pills draw on the card
    return frame


def _label(parent: tk.Misc, text: str = "", **options) -> tk.Label:
    options.setdefault("font", FONT)
    options.setdefault("fg", COLORS["fg"])
    return tk.Label(parent, text=text, bg=COLORS["card"], anchor="w", justify="left", **options)


def _shown_when_said(label: tk.Label, var: tk.StringVar, **pack) -> None:
    """A message takes no room until there is something in it."""

    def fit(*_args) -> None:
        if not label.winfo_exists():
            return
        if var.get():
            label.pack(fill="x", **pack)
        else:
            label.pack_forget()

    var.trace_add("write", fit)
    fit()


def _button(parent: tk.Misc, text: str, command, *, kind: str = "Secondary", small: bool = False) -> ttk.Button:
    if touch_mode():
        pad = TOUCH_ARROW_PAD if small else TOUCH_KEY_PAD
    else:
        pad = ARROW_PAD if small else KEY_PAD
    return ttk.Button(parent, text=text, command=command, cursor="hand2", style=pill_style(parent, kind),
                      padding=pad)


def _number(text: str, bad: int) -> int:
    """What was typed as a count, or `bad` (which Run refuses) when it is not one."""
    text = text.strip()
    return int(text) if text.isdecimal() and len(text) <= 4 else bad


def _why_not(error: str) -> str:
    """The refusal as a person can read it: the engine joins every reason into one line."""
    reasons = [reason for reason in error.split("; ") if reason]
    if len(reasons) < 2:
        text = f"Nothing was sent: {error}"
    else:
        text = "\n".join(["Nothing was sent. These are missing or need fixing:", *(f"• {r}" for r in reasons)])
    if any(reason.startswith("commands.json missing") for reason in reasons):
        text += "\nBuild and test commands go in .hive/implementation-loop/commands.json."
    return text


def _refusal(store, *args) -> str | None:
    """Why `store` could not keep what was typed, so the dialog can say it and stay open."""
    try:
        return store(*args)
    except OSError as exc:
        return f"Could not write the file: {exc}"


class ControlsDeck:
    """The chat drop-down, the loop blocks, and `+ Add loop`."""

    def __init__(self, app, parent: tk.Misc) -> None:
        self.app = app
        self.chat = ""  # session id or target id of the picked chat
        self.chat_label = ""
        self.guessed = False  # Hive picked the chat, not the person
        self.busy = False
        self.blocks: list[LoopBlock] = []
        self.ran: dict[str, LoopBlock] = {}  # loop kind -> the block that last pressed Run
        self.message = tk.StringVar(master=app.root, value="")
        self._targets: dict[str, str] = {}  # label in the chat list -> session or target id
        self._root_key: str | None = None
        self._after: str | None = None
        style = ttk.Style(app.root)
        style.configure("Deck.TCombobox", padding=(8, 16 if touch_mode() else 9))
        self.frame = tk.Frame(parent, bg=COLORS["bg"])
        self.frame.pack(fill="x")
        tk.Label(self.frame, text="Loops", font=FONT_SECTION, bg=COLORS["bg"], fg=COLORS["fg"],
                 anchor="w").pack(fill="x", padx=16, pady=(10, 0))
        self.project = tk.Label(self.frame, font=FONT, bg=COLORS["bg"], fg=COLORS["muted"], anchor="w",
                                justify="left")
        self.project.pack(fill="x", padx=16, pady=(2, 0))
        responsive.wrap_to_width(self.project)
        self._build_chat()
        self.host = tk.Frame(self.frame, bg=COLORS["bg"])
        self.foot = tk.Frame(self.frame, bg=COLORS["bg"])
        self.foot._hive_surface = COLORS["bg"]  # type: ignore[attr-defined]
        self.add_button = _button(self.foot, "+ Add loop", self.add_block)
        self.add_button.pack(anchor="w")
        self.frame.bind("<Destroy>", self._on_destroy, add="+")
        self.sync()
        self._tick()

    def _build_chat(self) -> None:
        self.chat_card = card(self.frame, padx=16, pady=4)
        row = _frame(self.chat_card)
        row.pack(fill="x", padx=12, pady=(8, 8))
        pair = _frame(row)
        pair.pack(side="left")
        _label(pair, "Send loops to", font=FONT_BOLD).pack(side="left", padx=(0, 8))
        self.chat_var = tk.StringVar(master=self.app.root)
        self.chat_box = ttk.Combobox(pair, textvariable=self.chat_var, state="readonly", width=40,
                                     style="Deck.TCombobox",
                                     postcommand=lambda: self.refresh_chats(ides=True))
        self.chat_box.pack(side="left")
        self.chat_box.bind("<<ComboboxSelected>>", self._on_chat)
        self.look_button = _button(row, "↻ Refresh chats", self.look_again)
        self.look_button.pack(side="left")
        responsive.Flow(row)
        hint = _label(self.chat_card, "Each loop's Run sends its command to this chat.", fg=COLORS["muted"])
        responsive.wrap_to_width(hint)
        hint.pack(fill="x", padx=12, pady=(0, 8))
        note = _label(self.chat_card, textvariable=self.message, fg=COLORS["muted"])
        responsive.wrap_to_width(note)
        _shown_when_said(note, self.message, padx=12, pady=(0, 6))

    # -- state ----------------------------------------------------------------

    def root_path(self) -> Path | None:
        root = self.app._codespec_project_root()
        return root if root is not None and root.is_dir() else None

    def sync(self) -> None:
        """Follow the active project: its chats and a fresh set of blocks."""
        root = self.root_path()
        self.project.configure(text=f"Runs on: {root}" if root else
                               "No project linked. Link a project on the Projects tab.")
        key = str(root or "")
        if key != self._root_key:
            self._root_key = key
            for block in self.blocks:
                block.box.destroy()
            self.blocks, self.ran = [], {}
            self.chat = self.chat_label = ""
            self.guessed = False
            self.chat_var.set("")
            self.message.set("")
            if root is None:
                self.chat_card.pack_forget()
                self.host.pack_forget()
                self.foot.pack_forget()
            else:
                self.chat_card.pack(fill="x", padx=16, pady=4)
                self.host.pack(fill="x")
                self.foot.pack(fill="x", padx=16, pady=(4, 8))
                self.blocks = [LoopBlock(self, self.new_panel("steps")),
                               LoopBlock(self, self.new_panel("spec"), folded=True)]
            self.refresh_chats()
        self.draw()

    def new_panel(self, mode: str) -> cards.Panel:
        """The settings a block starts with: the project's active feature, team, and fix limit."""
        panel = cards.Panel(mode=mode)
        root = self.root_path()
        if root is not None:
            active = self.app._active_feature_label()
            panel.feature = active if active in cards.features(root) else ""
            panel.team = cards.coding.read_installed_pack(root) or cards.coding.PACK_1
            panel.fixes = cards.bug_hunt.installed_run_settings(root).get("iterations") or panel.fixes
        return panel

    def add_block(self, mode: str = "steps") -> LoopBlock | None:
        if self.root_path() is None or self.busy:
            return None
        block = LoopBlock(self, self.new_panel(mode))
        self.blocks.append(block)
        self.draw()
        return block

    def remove_block(self, block: LoopBlock) -> None:
        root = self.root_path()
        if root is None or self.busy or len(self.blocks) == 1:
            return
        if self.holds_the_only_stop(root, block):
            block.message.set("This block can stop the running list. Stop it before removing the block.")
            return
        self.blocks.remove(block)
        self.ran = {mode: b for mode, b in self.ran.items() if b is not block}
        block.box.destroy()
        self.draw()

    def holds_the_only_stop(self, root: Path, block: LoopBlock) -> bool:
        """True when no other block would be left showing Stop for a running step list."""
        others = any(b is not block and b.panel.mode == "steps" for b in self.blocks)
        return block.panel.mode == "steps" and not others and cards.status(root, block.panel).running

    def show_mode(self, mode: str) -> None:
        """Home shortcut: open a block for this loop, adding one if there is none."""
        block = next((b for b in self.blocks if b.panel.mode == mode), None) or self.add_block(mode)
        if block is not None:
            block.folded = False
            self.draw()

    def owner(self, root: Path, mode: str) -> LoopBlock | None:
        """The one block that shows this loop's progress, Stop, and next step."""
        mine = [b for b in self.blocks if b.panel.mode == mode]
        if not mine:
            return None
        ran = self.ran.get(mode)
        ran = ran if ran in mine else None
        if ran is not None and cards.runs_this(root, ran.panel):
            return ran
        return next((b for b in mine if cards.runs_this(root, b.panel)), None) or ran or mine[0]

    # -- chat -----------------------------------------------------------------

    def refresh_chats(self, *, ides: bool = False) -> None:
        root = self.root_path()
        chats: dict[str, str] = {}
        places: dict[str, str] = {}
        listed = True
        agents: dict[str, str] = {}
        if root is not None:
            try:
                chats = self.app.controls_chat_choices(pager_onboard.open_chats(root))
                agents = other_agents(root)
                places = dict(agents)
            except (pager.PagerError, OSError) as exc:
                self.message.set(f"Cannot list chats: {exc}")
                listed = False
            if ides:  # looking for IDEs takes a moment: only when the list is opened
                try:
                    places.update(ide_targets.chat_entries(root))
                except OSError:
                    places[ide_targets.COPY_LABEL] = ide_targets.COPY_ID
        if root is not None and self.chat.startswith(ide_targets.PREFIX) and self.chat not in places.values():
            places[self.chat_label] = self.chat  # the picked entry stays in the list
        found = None
        if root is not None and listed and not self.chat:
            found = self._only_candidate(root, chats, agents)
            if found and found[1].startswith(ide_targets.PREFIX):  # a window: chats are listed already
                places.setdefault(*found)
        self._targets = dict(chats)
        for label, target in places.items():  # an entry must not take over a chat of the same name
            self.app.add_chat_choice(self._targets, label, target)
        self.chat_box.configure(values=list(self._targets))
        label = next((label for label, target in self._targets.items() if target == self.chat), None)
        if self.chat and label:  # a chat's tab may have been renamed
            self.chat_label = label
            self.chat_var.set(label)
        elif self.chat and ":" not in self.chat and listed:  # an unreadable list says nothing about it
            self.chat = self.chat_label = ""  # the picked chat has closed
            self.guessed = False
            self.chat_var.set("")
            self.message.set("The chat you picked has closed. Pick another.")
            self.draw()
        elif found:
            self.chat_label, self.chat = found
            self.guessed = True
            self.chat_var.set(self.chat_label)
            self.message.set(f'Picked "{self.chat_label}": the only one found on this project.')
            self.draw()

    def _only_candidate(self, root: Path, chats: dict[str, str], agents: dict[str, str]) -> tuple[str, str] | None:
        """(label, target) when only one thing can be meant (R29): no editor says which chat is in front."""
        if chats or agents:
            return next(iter(chats.items())) if len(chats) == 1 and not agents else None
        try:
            keys = {w.key for w in ide_windows.windows_showing(root, ide_windows.open_windows())}
        except OSError:
            return None
        if len(keys) != 1:
            return None
        key = keys.pop()
        return f"{editor_name(key)}: open window (paste)", ide_targets.PASTE_PREFIX + key

    def ask_for_chat(self, block: LoopBlock) -> None:
        """Run was pressed with no chat: look again, and send nothing on this press."""
        self.refresh_chats(ides=True)
        block.message.set(f"Picked {self.chat_label}. Press Run again to send." if self.chat else NEEDS_CHAT)
        if not self.chat:
            if not self.message.get():  # the list is scrolled to: say why there, too
                self.message.set(NEEDS_CHAT)
            canvas = getattr(self.app, "_controls_canvas", None)
            if canvas is not None:
                canvas.yview_moveto(0)
            self.chat_box.focus_set()
        self.draw()

    def look_again(self) -> None:
        self.message.set("")
        had_guessed = self.guessed and self.root_path() is not None  # a gone folder says nothing
        if had_guessed:  # what was the only candidate may not be any more
            self.chat = self.chat_label = ""
            self.guessed = False
            self.chat_var.set("")
        self.refresh_chats()
        if had_guessed and not self.chat and not self.message.get():
            self.message.set("Hive can no longer tell which chat you mean. Pick one.")
        self.draw()  # each block's sentence and Run name the chat

    def pick_chat(self, session: str, label: str) -> None:
        self.chat, self.chat_label = session, label
        self.guessed = False
        self.chat_var.set(label)
        self.message.set("")
        for block in self.blocks:
            block.outcome.set("")
            if block.message.get() == NEEDS_CHAT:
                block.message.set("")
        self.draw()

    def _on_chat(self, _event=None) -> None:
        label = self.chat_var.get()
        self.pick_chat(self._targets.get(label, ""), label)

    # -- drawing --------------------------------------------------------------

    def draw(self) -> None:
        if not self.frame.winfo_exists():
            return
        state = "disabled" if self.busy else "normal"
        self.chat_box.configure(state="disabled" if self.busy else "readonly")
        self.look_button.configure(state=state)
        self.add_button.configure(state=state)
        root = self.root_path()
        if root is None:
            self._say_folder_gone()
            return
        if self.blocks:
            self.project.configure(text=f"Runs on: {root}")
        for block in self.blocks:
            block.draw(root)

    def _say_folder_gone(self) -> None:
        """The folder vanished under the blocks (deleted, drive unplugged): keep their settings, lock them."""
        if not self.blocks:
            return
        self.project.configure(text=f"This project folder cannot be found: {self._root_key}")
        self.add_button.configure(state="disabled")
        for block in self.blocks:
            block.lock()

    def _tick(self) -> None:
        if not self.frame.winfo_exists():
            return
        if not self.busy and self.frame.winfo_viewable():
            root = self.root_path()
            if root is None:
                self._say_folder_gone()
            elif self.blocks and str(self.project.cget("text")).startswith("This project folder cannot"):
                self.draw()  # it is back
            else:
                for block in self.blocks:
                    block.draw_run(root, cards.is_set_up(root, block.panel.mode))
        self._after = self.app.root.after(REFRESH_MS, self._tick)

    def _on_destroy(self, event) -> None:
        if event.widget is self.frame and self._after is not None:
            try:
                self.app.root.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    # -- work off the window's thread ------------------------------------------

    def background(self, work, done) -> None:
        """Run `work`; `done` gets its dict. A result for a project the user has left is dropped."""
        origin = self.app._active_link_key()
        self.busy = True
        self.draw()

        def finish(result: dict) -> None:
            self.busy = False
            if origin == self.app._active_link_key():
                done(result)
            if self.frame.winfo_exists():
                self.draw()

        self.app._run_bg(work, finish)


class LoopBlock:
    """One loop: its drop-down, its settings, its Run, and what became of it."""

    def __init__(self, deck: ControlsDeck, panel: cards.Panel, *, folded: bool = False) -> None:
        self.deck = deck
        self.app = deck.app
        self.panel = panel
        self.folded = folded
        self.saved_name = ""
        self.message = tk.StringVar(master=self.app.root, value="")
        self.outcome = tk.StringVar(master=self.app.root, value="")
        self.inst = {"execute_outcome": self.outcome, "last": self.message}
        self.w: dict[str, tk.Widget] = {}  # settings by name, to fill, lock, and give focus back
        self.run_buttons: list[ttk.Button] = []
        self._shape: tuple | None = None
        self._run_labels: tuple[str, ...] = ()
        self.box = card(deck.host, padx=16, pady=4)
        self._build_head()
        self.body = _frame(self.box)
        self.body.pack(fill="x", padx=12)
        self._build_run()
        self._scrolls_the_page(self.box)

    # -- layout ---------------------------------------------------------------

    def _build_head(self) -> None:
        head = _frame(self.box)
        head.pack(fill="x", padx=12, pady=(8, 4))
        self.fold_button = _button(head, "▾", self.toggle_fold, small=True)
        self.fold_button.pack(side="left")
        pair = _frame(head)
        pair.pack(side="left")
        _label(pair, "Loop", font=FONT_BOLD).pack(side="left", padx=(0, 8))
        self.kind_var = tk.StringVar(master=self.app.root)
        self.kind_box = ttk.Combobox(pair, textvariable=self.kind_var, state="readonly", width=18,
                                     style="Deck.TCombobox", values=list(cards.MODES.values()))
        self.kind_box.pack(side="left")
        self.kind_box.bind("<<ComboboxSelected>>", lambda _e: self.pick_kind(self.kind_var.get()))
        self.remove_button = _button(head, "✕", lambda: self.deck.remove_block(self), small=True)
        self.remove_button.pack(side="left")
        responsive.Flow(head)

    def _build_run(self) -> None:
        box = _frame(self.box)
        box.pack(fill="x", padx=12, pady=(0, 8))
        self.sentence = _label(box, font=FONT_BOLD)
        self.run_row = _frame(box)
        self.run_row.pack(fill="x", pady=(4, 0))
        self.run_title = _label(box, fg=COLORS["muted"])
        self.run_title.pack(fill="x", pady=(4, 0))
        self.bar = ttk.Progressbar(box, mode="determinate", maximum=1)
        self.note = _label(box, textvariable=self.message, fg=COLORS["muted"])
        for label in (self.sentence, self.run_title, self.note):
            responsive.wrap_to_width(label)
        _shown_when_said(self.note, self.message)
        self.message.trace_add("write", self._on_answer)

    def _on_answer(self, *_args) -> None:
        if self.message.get():  # the page lays out on a short delay, so look after it has
            self.app.root.after(200, self._show_answer)

    def _show_answer(self) -> None:
        """Run answers under its button: from a button low in the window the answer lands out of sight."""
        canvas = getattr(self.app, "_controls_canvas", None)
        if canvas is None or not self.note.winfo_exists() or not self.note.winfo_viewable():
            return
        flush = getattr(canvas, "_hive_flush_scroll_layout", None)
        if flush is not None:
            flush()
        run_top = self.run_row.winfo_rooty() - canvas.winfo_rooty()
        below = self.note.winfo_rooty() + self.note.winfo_height() - canvas.winfo_rooty() - canvas.winfo_height()
        region = canvas.bbox("all")
        if below <= 0 or region is None or not 0 <= run_top < canvas.winfo_height():
            return  # it is in view, or the person has scrolled somewhere else
        # never so far that the button they just pressed leaves the window
        canvas.yview_moveto((canvas.canvasy(0) + min(below + 8, run_top)) / region[3])

    def _field(self, row: tk.Frame, key: str, title: str, width: int, picked) -> ttk.Combobox:
        """A titled drop-down that stays in one piece when its row wraps. `picked` gets the chosen text."""
        pair = _frame(row)
        pair.pack(side="left")
        if title:
            _label(pair, title).pack(side="left", padx=(0, 6))
        var = tk.StringVar(master=self.app.root)
        box = ttk.Combobox(pair, textvariable=var, state="readonly", width=width, style="Deck.TCombobox")
        box.var = var  # type: ignore[attr-defined]
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda _e: picked(var.get()))
        self.w[key] = box
        return box

    def _typed(self, row: tk.Frame, key: str, title: str, width: int, parse, choices=()) -> None:
        """A titled box the person can type in (with offers to pick from when `choices`). Each change is kept."""
        pair = _frame(row)
        pair.pack(side="left")
        _label(pair, title).pack(side="left", padx=(0, 6))
        var = tk.StringVar(master=self.app.root)
        if choices:
            box = ttk.Combobox(pair, textvariable=var, width=width, style="Deck.TCombobox",
                               values=[str(v) for v in choices])
        else:
            box = ttk.Entry(pair, textvariable=var, width=width, font=FONT)
        box.var, box.parse = var, parse  # type: ignore[union-attr]
        box.pack(side="left", ipady=0 if choices else (17 if touch_mode() else 11))

        def keep(*_args) -> None:
            if parse(var.get()) != getattr(self.panel, key):
                self.set(key, parse(var.get()))

        var.trace_add("write", keep)
        self.w[key] = box

    def _row(self) -> tk.Frame:
        row = _frame(self.body)
        row.pack(fill="x", pady=(0, 6))
        return row

    def _build_body(self, root: Path, ready: bool) -> None:
        focused = self._focused()
        for child in self.body.winfo_children():
            child.destroy()
        self.w = {}
        mode = self.panel.mode
        if not ready:
            row = self._row()
            _label(row, "This loop is not set up in the project yet.").pack(side="left")
            self.w["setup"] = _button(row, "Set up", self.set_up, kind="Primary")
            self.w["setup"].pack(side="left")
            responsive.Flow(row)
        elif mode == "steps":
            self._build_steps(root)
        elif mode == "spec":
            row = self._row()
            box = self._field(row, "feature", "Feature", 30, lambda v: self.set("feature", v))
            box.configure(postcommand=lambda: self._fill(root))  # features retired since the last draw
            self._field(row, "team", "Team", 14, self.pick_team)
            responsive.Flow(row)
        elif mode == "light":
            row = self._row()
            self._typed(row, "focus", "Look for", 40, str)
            responsive.Flow(row)
            row = self._row()
            self._typed(row, "loops", "Loops", 5, lambda t: _number(t, 0), cards.LOOP_CHOICES)
            self._typed(row, "pause", "Seconds between loops", 5, lambda t: _number(t, -1), cards.PAUSE_CHOICES)
            responsive.Flow(row)
        else:
            row = self._row()
            self._field(row, "fixes", "Stop after this many fixes", 6, lambda v: self.set("fixes", int(v)))
            responsive.Flow(row)
        row = self._row()
        self._field(row, "saved", "Saved", 24, self.load)
        for key, text, command in (("save", "Save…", self.save), ("delete", "Delete", self.delete_saved)):
            self.w[key] = _button(row, text, command)
            self.w[key].pack(side="left")
        responsive.Flow(row)
        if cards.saved_is_damaged(root):
            note = _label(self.body, f"{cards.SAVED_PATH.as_posix()} cannot be read, so the saved ones are examples.",
                          fg=COLORS["muted"])
            note.pack(fill="x", pady=(0, 6))
            responsive.wrap_to_width(note)
        self._scrolls_the_page(self.body)
        if focused in self.w:
            self.w[focused].focus_set()

    def _scrolls_the_page(self, parent: tk.Misc) -> None:
        """The wheel over these widgets moves the page. Unbound, it would change a drop-down's choice."""
        canvas = getattr(self.app, "_controls_canvas", None)
        if canvas is not None:
            self.app._bind_page_wheel_children(parent, canvas)

    def _build_steps(self, root: Path) -> None:
        steps = self.panel.steps
        for index, name in enumerate(steps):
            row = self._row()
            for key, text, command in (("drop", "✕", self.drop_step), ("down", "▼", self.move_down),
                                       ("up", "▲", self.move_up)):  # packed from the right
                button = _button(row, text, lambda i=index, run=command: run(i), small=True)
                button.pack(side="right", padx=(4, 0))
                self.w[f"{key}{index}"] = button
            for key in ("up", "down", "drop"):  # Tab goes left to right, as they are seen
                self.w[f"{key}{index}"].lift()
            line = _label(row, f"{index + 1}. {name}")
            line.pack(side="left", fill="x", expand=True)
            responsive.wrap_to_width(line)
        row = self._row()
        self._field(row, "add", "", 24, self.add_step)
        if any(name not in agnostic_loop.BUILTIN_STEPS for name in agnostic_loop.step_names(root)):
            self._field(row, "delete_own", "", 24, self.delete_own_step)
        responsive.Flow(row)
        row = self._row()
        self._field(row, "where", "Where", 18, self.pick_where)
        self._field(row, "times", "Times", 4, lambda v: self.set("rounds", int(v)))
        responsive.Flow(row)

    def _focused(self) -> str:
        try:
            here = self.app.root.focus_get()
        except (KeyError, tk.TclError):  # focus inside a drop-down's list has no Python widget
            return ""
        return next((key for key, widget in self.w.items() if widget is here), "")

    # -- drawing --------------------------------------------------------------

    def draw(self, root: Path) -> None:
        panel = self.panel
        ready = cards.is_set_up(root, panel.mode)
        self.kind_var.set(cards.MODES[panel.mode])
        self.fold_button.configure(text="▸" if self.folded else "▾")
        if self.folded:
            self.body.pack_forget()
            self.sentence.pack_forget()
        else:
            if not self.body.winfo_manager():
                self.body.pack(fill="x", padx=12, before=self.run_row.master)
            if not self.sentence.winfo_manager():
                self.sentence.pack(fill="x", before=self.run_row)
        # rebuilt only when rows come or go, so keyboard focus stays put otherwise
        own = tuple(agnostic_loop.step_names(root)) if panel.mode == "steps" else ()
        shape = (panel.mode, ready, tuple(panel.steps) if panel.mode == "steps" else (), own,
                 cards.saved_is_damaged(root))
        if shape != self._shape:
            self._build_body(root, ready)
            self._shape = shape
        self._fill(root)
        busy = self.deck.busy
        for widget in self.w.values():
            picks_only = isinstance(widget, ttk.Combobox) and not hasattr(widget, "parse")
            state = "readonly" if picks_only else "normal"
            widget.configure(state="disabled" if busy else state)
        if "delete" in self.w and self.saved_name not in cards.load_saved(root):
            self.w["delete"].configure(state="disabled")
        if "up0" in self.w:
            self.w["up0"].configure(state="disabled")
            self.w[f"down{len(panel.steps) - 1}"].configure(state="disabled")
        self.kind_box.configure(state="disabled" if busy else "readonly")
        self.fold_button.configure(state="disabled" if busy else "normal")
        self.remove_button.configure(state="disabled" if busy or len(self.deck.blocks) == 1 else "normal")
        self.draw_run(root, ready)

    def _fill(self, root: Path) -> None:
        """Put the current choices into the drop-downs."""
        panel = self.panel

        def show(key: str, value: str, values: list[str]) -> None:
            box = self.w.get(key)
            if box is not None:
                box.configure(values=values)
                box.var.set(value)  # type: ignore[attr-defined]

        show("add", ADD_STEP,
             [n for n in agnostic_loop.step_names(root) if n not in panel.steps] + [OWN_STEP])
        show("delete_own", DELETE_STEP,
             [n for n in agnostic_loop.step_names(root) if n not in agnostic_loop.BUILTIN_STEPS])
        picked = [] if panel.where in cards.WHERE else [panel.where]
        show("where", panel.where, [*cards.WHERE, *picked, CHOOSE_FOLDER])
        show("times", str(panel.rounds), [str(v) for v in sorted({*cards.ROUND_CHOICES, panel.rounds})])
        show("fixes", str(panel.fixes), [str(v) for v in sorted({*cards.FIX_CHOICES, panel.fixes})])
        show("feature", panel.feature, visible_features(
            cards.features(root), retired_features(RepoPaths(root=root)), keep=panel.feature,
        ) if "feature" in self.w else [])
        show("team", cards.TEAMS.get(panel.team, panel.team), list(cards.TEAMS.values()))
        for key in ("focus", "loops", "pause"):
            box = self.w.get(key)
            # only when it says something else: rewriting what is being typed would move the cursor
            if box is not None and box.parse(box.var.get()) != getattr(panel, key):  # type: ignore[attr-defined]
                box.var.set(str(getattr(panel, key)))  # type: ignore[attr-defined]
        saved = cards.load_saved(root)
        show("saved", self.saved_name if self.saved_name in saved else CHOOSE_SAVED, list(saved))

    def draw_run(self, root: Path, ready: bool) -> None:
        panel = self.panel
        mine = self.deck.owner(root, panel.mode) is self
        if not ready:
            state = cards.Status(text="Set up first.")
        else:
            state = cards.status(root, panel) if mine else cards.Status()
        self.run_title.configure(text=state.text)
        self.sentence.configure(text=panel.sentence(self.deck.chat_label))
        if state.done:  # an empty bar reads as a grey line
            if not self.bar.winfo_manager():
                self.bar.pack(fill="x", pady=(4, 0), after=self.run_title)
            self.bar.configure(value=state.done / state.total)
        else:
            self.bar.pack_forget()
        resume = ready and mine and cards.can_continue(root, panel)
        run = "▶ Continue" if resume else "▶ Run"
        keys: list[tuple[str, object]] = [(run, self.run)]
        if resume:
            keys.append(("Start over", self.start_over))
        if state.running and panel.mode == "steps":
            keys.append(("■ Stop after this step", self.stop))
        if state.next_step:
            keys.append((NEXT_LABELS[state.next_step], lambda s=state.next_step: self.next_step(s)))
        labels = tuple(label for label, _command in keys)
        if labels != self._run_labels:
            for child in self.run_row.winfo_children():
                child.destroy()
            self.run_buttons = [_button(self.run_row, label, command, kind="Primary" if label == run else "Secondary")
                                for label, command in keys]
            for button in self.run_buttons:
                button.pack(side="left")
            responsive.Flow(self.run_row)
            self._run_labels = labels
        for button, (_label_text, command) in zip(self.run_buttons, keys):
            button.configure(command=command, state="disabled" if self.deck.busy else "normal")
        if self.deck.busy or panel.missing() or not ready:
            self.run_buttons[0].configure(state="disabled")

    def lock(self) -> None:
        """Nothing here can be pressed."""
        for widget in (*self.w.values(), *self.run_buttons, self.kind_box, self.fold_button, self.remove_button):
            widget.configure(state="disabled")

    # -- presses --------------------------------------------------------------

    def _changed(self, said: str = "") -> None:
        self.message.set(said)
        self.outcome.set("")
        self.deck.draw()

    def set(self, name: str, value) -> None:
        setattr(self.panel, name, value)
        self._changed()

    def toggle_fold(self) -> None:
        self.folded = not self.folded
        self.deck.draw()

    def pick_kind(self, label: str) -> None:
        mode = next((mode for mode, name in cards.MODES.items() if name == label), self.panel.mode)
        if mode != self.panel.mode and self._keeps_its_loop():
            return
        self.folded = False
        self.saved_name = ""
        self.set("mode", mode)

    def _keeps_its_loop(self) -> bool:
        """Refuse, and say why, a change that would take Stop off the screen."""
        root = self.deck.root_path()
        if root is None or not self.deck.holds_the_only_stop(root, self):
            return False
        self._changed("This block can stop the running list. Stop it first, or add another block.")
        return True

    def pick_team(self, label: str) -> None:
        self.set("team", next((pack for pack, name in cards.TEAMS.items() if name == label), self.panel.team))

    def pick_where(self, label: str) -> None:
        if label != CHOOSE_FOLDER:
            self.set("where", label)
            return
        root = self.deck.root_path()
        if root is None:
            return
        picked = filedialog.askdirectory(parent=self.app.root, initialdir=str(root), title="Work on which folder?")
        if not picked:
            self.deck.draw()  # puts the choice that was there back in the box
            return
        try:
            inside = Path(picked).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            self._changed("Choose a folder inside this project.")
            return
        self.set("where", "Whole project" if inside == "." else inside)

    def add_step(self, name: str) -> None:
        root = self.deck.root_path()
        if root is None:
            return
        if name == OWN_STEP:
            answer = dialogs.ask_name(self.app, "Your own step", instruction=True,
                                      keep=lambda n, text: _refusal(agnostic_loop.add_own_step, root, n, text))
            if answer is None:
                self.deck.draw()
                return
            name = " ".join(answer[0].split())
        full = name not in self.panel.steps and len(self.panel.steps) >= agnostic_loop.MAX_STEPS
        if name not in self.panel.steps:
            self.panel.toggle(name)
        self._changed(f"A list holds {agnostic_loop.MAX_STEPS} steps." if full else "")

    def drop_step(self, index: int) -> None:
        del self.panel.steps[index]
        self._changed()

    def move_up(self, index: int) -> None:
        self._move(index, index - 1, "up")

    def move_down(self, index: int) -> None:
        self._move(index, index + 1, "down")

    def _move(self, index: int, to: int, arrow: str) -> None:
        steps = self.panel.steps
        if not (0 <= index < len(steps) and 0 <= to < len(steps)):
            return
        had_focus = self._focused() == f"{arrow}{index}"
        steps[index], steps[to] = steps[to], steps[index]
        self._changed()
        if had_focus:  # it follows the step, so pressing again moves the same one
            at_end = to == 0 if arrow == "up" else to == len(steps) - 1
            other = "down" if arrow == "up" else "up"
            self.w[f"{other if at_end else arrow}{to}"].focus_set()

    def delete_own_step(self, name: str) -> None:
        root = self.deck.root_path()
        if root is None:
            return
        said = ""
        if agnostic_loop.step_in_use(root, name):
            said = f"\"{name}\" is in a list that has not finished. Run another list first."
        elif dialogs.ask(self.app, f"Delete the step \"{name}\"?", "Saved combinations that use it will no longer run.",
                         "Delete", "Keep"):
            try:
                agnostic_loop.remove_own_step(root, name)
            except (OSError, ValueError) as exc:
                said = f"Could not delete it: {exc}"
            else:
                for block in self.deck.blocks:
                    if name in block.panel.steps:
                        block.panel.steps.remove(name)
        self._changed(said)

    def load(self, name: str) -> None:
        """Put a saved combination into this block."""
        root = self.deck.root_path()
        if root is None:
            return
        combination = cards.load_saved(root).get(name, {})
        if combination.get("mode", self.panel.mode) != self.panel.mode and self._keeps_its_loop():
            return
        self.saved_name = name
        self.panel.apply(combination)
        gone = [s for s in self.panel.steps if s not in agnostic_loop.step_names(root)]
        self.panel.steps = [s for s in self.panel.steps if s not in gone]
        said = f"These steps no longer exist: {', '.join(gone)}" if gone else ""
        if self.panel.feature and self.panel.feature not in cards.features(root):
            said = f"This feature no longer exists: {self.panel.feature}"
            self.panel.feature = ""
        if cards.folder_gone(root, self.panel):
            said = f"This folder no longer exists: {self.panel.where}"
            self.panel.where = "Whole project"
        self._changed(said)

    def save(self) -> None:
        root = self.deck.root_path()
        if root is None:
            return
        if self.panel.missing():
            self.message.set(self.panel.missing())
            return
        combination = self.panel.combination()
        warned: set[str] = set()

        def keep(name: str, _text: str) -> str | None:
            name = " ".join(name.split())
            old = None if cards.saved_is_damaged(root) else cards.load_saved(root).get(name)
            if old not in (None, combination) and name not in warned:
                warned.add(name)
                return f"\"{name}\" is already saved. Press Save again to replace it."
            return _refusal(cards.save_combination, root, name, combination)

        answer = dialogs.ask_name(self.app, "Name this combination", keep=keep)
        if answer:
            self.saved_name = " ".join(answer[0].split())
            self.message.set("Saved.")
        self.deck.draw()

    def delete_saved(self) -> None:
        root = self.deck.root_path()
        name = self.saved_name
        if root is None or self.deck.busy or name not in cards.load_saved(root):
            return
        if dialogs.ask(self.app, f"Delete \"{name}\"?", "Only the saved settings are deleted.", "Delete", "Keep"):
            try:
                cards.delete_saved(root, name)
            except OSError as exc:
                self.message.set(f"Could not delete it: {exc}")
            else:
                self.saved_name = ""
        self.deck.draw()

    def start_over(self) -> None:
        root = self.deck.root_path()
        if root is None:
            return
        drop = cards.step_open(root)
        if drop and not dialogs.ask(self.app, "A step is still open",
                                    "If no chat is working on it, it can be dropped.", "Drop it and start over"):
            return
        try:
            self.message.set(cards.start_over(root, drop_open=drop))
        except (OSError, ValueError) as exc:
            self.message.set(f"Could not start over: {exc}")
        self.deck.draw()

    def stop(self) -> None:
        root = self.deck.root_path()
        if root is None:
            return
        was_open = cards.step_open(root)
        try:
            agnostic_loop.stop(root)
        except OSError as exc:
            self.message.set(f"Could not stop: {exc}")
            return
        self.message.set("The current step will finish. No other step starts." if was_open
                         else "Stopped. No step was open, and none starts.")
        self.deck.draw()

    def set_up(self) -> None:
        root = self.deck.root_path()
        if root is None:
            return
        mode = self.panel.mode
        self.message.set("Setting up…")
        self.deck.background(lambda: {"error": cards.set_up(root, mode)},
                             lambda result: self.message.set(result.get("error") or "Set up."))

    # -- run ------------------------------------------------------------------

    def run(self) -> None:
        root = self.deck.root_path()
        chat = self.deck.chat
        if self.deck.busy or root is None or self.panel.missing():
            return
        if not chat:
            self.deck.ask_for_chat(self)
            return
        # only a Claude Code chat needs the hooks; the other targets hold a colon
        if ":" not in chat and not self.app._offer_execute_hooks(self.inst, root):
            return
        self.outcome.set("")
        self.message.set("Getting ready…")
        self.deck.ran[self.panel.mode] = self
        # the settings and the chat as they were at this press, also after a question
        panel = cards.Panel(**{**self.panel.__dict__, "steps": list(self.panel.steps)})
        cursor = chat in (f"{ide_targets.PREFIX}cursor", f"{ide_targets.PASTE_PREFIX}cursor")
        self._prepare(root, panel, set() if cursor else {cards.NO_HOOK}, chat)

    def _prepare(self, root: Path, panel: cards.Panel, answers: set[str], chat: str) -> None:
        def done(result: dict) -> None:
            prepared = result.get("prepared")
            if prepared is None:
                self.message.set(str(result.get("error") or "failed"))
            elif prepared.ask is not None:
                question = prepared.ask
                if dialogs.ask(self.app, question.title, question.text, question.button):
                    self._prepare(root, panel, answers | {question.key}, chat)
                else:
                    self.message.set("Nothing was sent.")
            elif not prepared.ok:
                self.message.set(_why_not(prepared.error))
            else:
                self._send(root, panel.mode, prepared, chat)

        self.deck.background(lambda: {"prepared": cards.prepare_or_ask(root, panel, answers, chat)}, done)

    def _send(self, root: Path, mode: str, prepared: cards.Prepared, session: str) -> None:
        loop = cards.LOOP_NAMES[mode]
        adapter = ClaudeChatTarget(anyway=True, note=prepared.note, line=prepared.line, file=prepared.file)  # busy was already asked while getting ready
        self.app._show_execute_outcome(self.inst, "sending")

        def done(result: dict) -> None:
            outcome = str(result.get("outcome") or "failed")
            detail = adapter.reason or str(result.get("error") or "")
            fallback = adapter.clipboard or EXECUTE_PHRASES.get(loop, "")
            if outcome in ("copied", "failed") and fallback:
                said = self.app._copy_execute_phrase(fallback)
                if outcome == "copied" and not session.startswith(ide_targets.PASTE_PREFIX):
                    detail = said
                else:
                    detail = f"{detail} {said}".strip()
            elif outcome == "opened":
                self.app._copy_execute_phrase(adapter.clipboard)  # in case the new chat did not appear
            self.app._show_execute_outcome(self.inst, outcome, detail)

        self.deck.background(lambda: {"outcome": execute_controls(loop, session, root, adapter)}, done)

    def next_step(self, step: str) -> None:
        from hive_planner.launcher import service

        root = self.deck.root_path()
        if root is None or self.deck.busy:
            return
        if step == "commit":
            question = cards.commit_question(root)
            if not dialogs.ask(self.app, question.title, question.text, question.button, "Not yet"):
                return
        role = cards.coding.codespec_role_for(root, self.panel.team, "handoff")

        def gate(cap: bool = False) -> None:
            def work() -> dict:
                if step == "check":
                    return service.run_project_implementation_loop_check(root)
                if step == "commit":
                    return service.run_project_implementation_loop_commit(root)
                return service.run_project_implementation_loop_handoff(root, role, continue_after_cap=cap)

            def done(result: dict) -> None:
                reason = str(result.get("blocked_reason") or result.get("error") or "")
                if not cap and "--continue-after-cap" in reason:
                    if dialogs.ask(self.app, "This loop has handed off many times", reason, "Keep going"):
                        gate(True)
                    return
                label = NEXT_LABELS[step]
                self.message.set(f"{label}: done." if result.get("ok") else f"{label}: {reason or 'failed'}")

            self.deck.background(work, done)

        gate()
