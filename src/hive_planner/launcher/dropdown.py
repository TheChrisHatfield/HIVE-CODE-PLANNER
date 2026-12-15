"""Drop-down lists large enough for a finger, with search by name (launcher-shell-style R20, R21).

`ChoiceList` is the list of rows. `Popup` is the drop-down that holds one, and `install` makes every
`ttk.Combobox` open it: only the Tk routine that posts the stock list is replaced, so a drop-down keeps
its values, events, post command, and disabled state.
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from hive_planner.launcher import popup_placement, theme
from hive_planner.launcher.settings_layout import px
from hive_planner.launcher.theme import COLORS, ENTRY_LOOK, bind_mousewheel

SEARCH_FROM = 9  # a shorter list is quicker to read than to search
MAX_ROWS = 10
MIN_WIDTH = 260
WATCH_MS = 150  # how often an open list checks that its field is still where it was
_TEXT_X = 16
_POST = "::ttk::combobox::Post"
_PRESS = "::ttk::combobox::Press"


def _fold(text: str) -> str:
    return " ".join(text.casefold().replace("_", " ").replace("-", " ").split())


def matching(values: list[str], query: str) -> list[str]:
    """The values that hold `query`: a name that starts with it first, then a word in one, then the rest."""
    needle = _fold(query)
    if not needle:
        return list(values)
    starts: list[str] = []
    words: list[str] = []
    inside: list[str] = []
    for value in values:
        name = _fold(value)
        if name.startswith(needle):
            starts.append(value)
        elif f" {needle}" in name:
            words.append(value)
        elif needle in name:
            inside.append(value)
    return starts + words + inside


def row_look(widget: tk.Misc) -> tuple[int, tuple[str, int]]:
    """(row height in pixels, font) for the input mode in use."""
    height, size = (48, 13) if theme.touch_mode() else (36, 11)
    font = ("Segoe UI", size)
    line = int(tkfont.Font(root=widget._root(), font=font).metrics("linespace"))
    return max(px(widget, height), line + 14), font


class ChoiceList(tk.Frame):
    """Rows of names drawn on a canvas, so that each is as tall as a finger needs."""

    def __init__(self, parent: tk.Misc, *, on_pick, rows: int = 8, hover: bool = True) -> None:
        super().__init__(parent, bg=COLORS["card"], highlightthickness=1, highlightbackground=COLORS["border"])
        self.on_pick = on_pick
        self.row_height, self.font = row_look(parent)
        self._measure = tkfont.Font(root=parent._root(), font=self.font).measure
        self._note_measure = tkfont.Font(root=parent._root(), font=theme.FONT_SUBTITLE).measure
        self.items: list[str] = []
        self.notes: dict[str, str] = {}
        self.chosen = ""  # the value in force, marked with a bar
        self.cursor = -1  # the row Enter would pick
        self.empty_text = "No match"
        self._pressed = -1
        self._before_press = -1
        self.canvas = tk.Canvas(self, bg=COLORS["card"], highlightthickness=0, takefocus=1,
                                width=MIN_WIDTH - 20, height=rows * self.row_height)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        bind_mousewheel(self.canvas)
        bind_mousewheel(self.bar, target=self.canvas)
        self.canvas.bind("<Configure>", lambda _e: self._paint(), add="+")
        self.canvas.bind("<ButtonPress-1>", self._press, add="+")
        self.canvas.bind("<ButtonRelease-1>", self._release, add="+")
        if hover:  # a drop-down follows the pointer, as a menu does; a list that stays on screen does not
            self.canvas.bind("<Motion>", self._hover, add="+")

    # -- content ---------------------------------------------------------------

    def set_items(self, items: list[str], *, chosen: str = "", notes: dict[str, str] | None = None,
                  cursor: str | None = None) -> None:
        """Show `items`. The highlight goes to `cursor`, else to `chosen`, else to the first row."""
        self.items = list(items)
        self.chosen = chosen
        self.notes = dict(notes or {})
        at = cursor if cursor in self.items else chosen
        self.cursor = self.items.index(at) if at in self.items else (0 if self.items else -1)
        self._pressed = -1
        self._paint()
        self.canvas.yview_moveto(0)
        self.see(self.cursor)

    def choose(self, value: str) -> None:
        """Move the mark and the highlight to `value` without moving the view more than needed to see it."""
        self.chosen = value
        if value in self.items:
            self.cursor = self.items.index(value)
        self._paint()
        self.see(self.cursor)

    def current(self) -> str | None:
        return self.items[self.cursor] if 0 <= self.cursor < len(self.items) else None

    def move(self, rows: int) -> str | None:
        if self.items:
            self._set_cursor(min(len(self.items) - 1, max(0, self.cursor + rows)))
            self.see(self.cursor)
        return self.current()

    def see(self, index: int) -> None:
        total = len(self.items) * self.row_height
        if index < 0 or total <= 0:
            return
        view = self._view_height()
        if total <= view:
            self.canvas.yview_moveto(0)
            return
        top = index * self.row_height
        first = self.canvas.canvasy(0)
        if top < first:
            self.canvas.yview_moveto(top / total)
        elif top + self.row_height > first + view:
            self.canvas.yview_moveto((top + self.row_height - view) / total)

    # -- drawing ---------------------------------------------------------------

    def _view_height(self) -> int:
        height = int(self.canvas.winfo_height())
        return height if height > 1 else int(self.canvas.cget("height"))

    def _fit(self, text: str, room: int) -> str:
        """`text`, cut short with an ellipsis when the row has no room for all of it."""
        if self._measure(text) <= room:
            return text
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if self._measure(text[:middle] + "\u2026") <= room:
                low = middle
            else:
                high = middle - 1
        return text[:low] + "\u2026"

    def _paint(self) -> None:
        canvas, h = self.canvas, self.row_height
        canvas.delete("all")
        width = int(canvas.winfo_width())
        if width <= 1:
            width = int(canvas.cget("width"))
        total = len(self.items) * h
        canvas.configure(scrollregion=(0, 0, width, max(total, self._view_height())))
        if total > self._view_height():
            if not self.bar.winfo_manager():
                self.bar.pack(side="right", fill="y", before=canvas)
        elif self.bar.winfo_manager():
            self.bar.pack_forget()
        if not self.items:
            canvas.create_text(_TEXT_X, h // 2, text=self.empty_text, anchor="w", font=self.font,
                               fill=COLORS["muted"])
        for index, value in enumerate(self.items):
            top = index * h
            canvas.create_rectangle(0, top, width, top + h, width=0, tags=(f"row{index}",),
                                    fill=COLORS["secondary"] if index == self.cursor else COLORS["card"])
            if value == self.chosen:
                canvas.create_rectangle(0, top + 6, 5, top + h - 6, width=0, fill=COLORS["primary"])
            note = self.notes.get(value, "")
            room = width - 2 * _TEXT_X - (self._note_measure(note) + _TEXT_X if note else 0)
            canvas.create_text(_TEXT_X, top + h // 2, text=self._fit(value, room), anchor="w", font=self.font,
                               fill=COLORS["fg"])
            if note:
                canvas.create_text(width - _TEXT_X, top + h // 2, text=note, anchor="e", font=theme.FONT_SUBTITLE,
                                   fill=COLORS["muted"])

    def _set_cursor(self, index: int) -> None:
        if index == self.cursor:
            return
        for row, fill in ((self.cursor, COLORS["card"]), (index, COLORS["secondary"])):
            if row >= 0:
                self.canvas.itemconfigure(f"row{row}", fill=fill)
        self.cursor = index

    # -- pointer ---------------------------------------------------------------

    def _row_at(self, event) -> int:
        index = int(self.canvas.canvasy(event.y) // self.row_height)
        inside = 0 <= event.x <= self.canvas.winfo_width() and 0 <= event.y <= self.canvas.winfo_height()
        return index if inside and 0 <= index < len(self.items) else -1

    def _press(self, event) -> None:
        self._pressed = self._row_at(event)
        self._before_press = self.cursor
        if self._pressed >= 0:
            self._set_cursor(self._pressed)

    def _release(self, event) -> None:
        pressed, self._pressed = self._pressed, -1
        # A drag that scrolled the list ends here too, and picks nothing. So does the release of the
        # press that opened the list: that press was not on a row.
        if pressed < 0:
            return
        if theme.touch_dragging() or self._row_at(event) != pressed:
            self._set_cursor(self._before_press)  # nothing picked: the highlight goes back
            return
        self.on_pick(self.items[pressed])

    def _hover(self, event) -> None:
        row = self._row_at(event)
        if row >= 0 and not theme.touch_dragging():
            self._set_cursor(row)


def search_entry(parent: tk.Misc, var: tk.StringVar) -> tk.Frame:
    """A labelled search field in its own row. The row's `entry` attribute takes the focus."""
    row = tk.Frame(parent, bg=COLORS["card"])
    _height, font = row_look(parent)
    tk.Label(row, text="Search", bg=COLORS["card"], fg=COLORS["muted"], font=font).pack(side="left", padx=(8, 8))
    entry = tk.Entry(row, textvariable=var, font=font, bg=COLORS["secondary"], fg=COLORS["fg"], **ENTRY_LOOK)
    entry.pack(side="left", fill="x", expand=True)
    row.entry = entry  # type: ignore[attr-defined]
    return row


def bind_list_keys(widget: tk.Misc, rows: ChoiceList, var: tk.StringVar, *, on_move=None) -> None:
    """Arrow keys, paging, Enter, and Tab completion for a search field and its list."""

    def step(amount: int):
        def handler(_event):
            value = rows.move(amount)
            if on_move is not None and value is not None:
                on_move(value)
            return "break"

        return handler

    def enter(_event):
        value = rows.current()
        if value is not None:
            rows.on_pick(value)
        return "break"

    def complete(_event):
        value = rows.current()
        if value is None or not var.get() or var.get() == value:
            return None  # Tab moves on as usual
        var.set(value)
        try:
            widget.icursor("end")  # type: ignore[attr-defined]
        except (AttributeError, tk.TclError):
            pass
        return "break"

    # The list takes the same keys: Tab from the search field lands on it.
    for target in {widget, rows.canvas}:
        for sequence, amount in (("<Up>", -1), ("<Down>", 1), ("<Prior>", -MAX_ROWS), ("<Next>", MAX_ROWS)):
            target.bind(sequence, step(amount))
        target.bind("<Return>", enter)
        target.bind("<KP_Enter>", enter)
    widget.bind("<Tab>", complete)


def screen_of(widget: tk.Misc) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of the monitor the middle of `widget` is on, else of the whole desktop."""
    x = widget.winfo_rootx() + widget.winfo_width() // 2
    y = widget.winfo_rooty() + widget.winfo_height() // 2
    for left, top, right, bottom in popup_placement.list_monitors():
        if left <= x < right and top <= y < bottom:
            return left, top, right, bottom
    left, top = widget.winfo_vrootx(), widget.winfo_vrooty()
    return (left, top, left + (widget.winfo_vrootwidth() or widget.winfo_screenwidth()),
            top + (widget.winfo_vrootheight() or widget.winfo_screenheight()))


class Popup:
    """The list of one drop-down."""

    def __init__(self, box: ttk.Combobox) -> None:
        self.box = box
        self.root = box._root()
        self.closed = False
        self.holds_grab = False
        self.give_back = None  # returns the keyboard the app took for the search field (R19)
        self.values = self._values()
        self.previous_grab = self._grab_holder()
        window = self.window = tk.Toplevel(box)
        window._hive_dropdown = True  # type: ignore[attr-defined]  # a tap here does not end typing (R19)
        window.withdraw()
        window.overrideredirect(True)
        window.configure(bg=COLORS["border"])
        body = tk.Frame(window, bg=COLORS["card"])
        body.pack(fill="both", expand=True, padx=1, pady=1)
        self.query = tk.StringVar(master=window)
        search = None
        if len(self.values) >= SEARCH_FROM:
            search = search_entry(body, self.query)
            search.pack(fill="x", padx=4, pady=6)
        row_height, font = row_look(box)
        self.screen = screen_of(box)
        left, top, right, bottom = self.screen
        room = int((bottom - top) * 0.6) // row_height
        rows = max(1, min(len(self.values), MAX_ROWS, max(3, room)))
        self.rows = ChoiceList(body, on_pick=self.pick, rows=rows)
        self.rows.empty_text = "No match" if self.values else "Nothing to choose"
        measure = tkfont.Font(root=self.root, font=font).measure
        widest = max((measure(value) for value in self.values), default=0)
        width = max(box.winfo_width(), widest + 2 * _TEXT_X + 24, MIN_WIDTH)
        width = min(width, right - left - 16)
        self.rows.canvas.configure(width=width - 24)
        self.rows.pack(fill="both", expand=True)
        self.rows.set_items(self.values, chosen=box.get())
        self.focus_widget: tk.Misc = search.entry if search is not None else self.rows.canvas  # type: ignore[attr-defined]
        bind_list_keys(self.focus_widget, self.rows, self.query)
        self.query.trace_add("write", self._filter)
        window.bind("<Escape>", lambda _e: self.close())
        window.bind("<ButtonPress>", self._press, add="+")
        window.bind("<FocusOut>", self._focus_left, add="+")
        window.bind("<Destroy>", self._destroyed, add="+")
        bind_mousewheel(window, target=self.rows.canvas)
        if search is not None:
            # The app may have to take the keyboard first, for typing to reach the search field (R19).
            take_keyboard = getattr(self.root, "_hive_list_needs_keyboard", None)
            if take_keyboard is not None:
                self.give_back = take_keyboard(box)
        self._place(width)
        self.field_at = self._field_at()
        self.root.after(WATCH_MS, self._watch)

    def _values(self) -> list[str]:
        return [str(value) for value in self.box.tk.splitlist(self.box.cget("values"))]

    def _grab_holder(self) -> tk.Misc | None:
        try:
            return self.box.grab_current()
        except (KeyError, tk.TclError):
            return None

    def _place(self, width: int) -> None:
        window, box = self.window, self.box
        window.update_idletasks()
        height = window.winfo_reqheight()
        left, top, right, bottom = self.screen
        x, above = box.winfo_rootx(), box.winfo_rooty()
        y = above + box.winfo_height() + 2
        if y + height > bottom - 8:
            y = above - height - 2
        y = max(top, min(y, bottom - height - 8))  # also when the field itself is scrolled off the screen
        x = max(left, min(x, right - width - 8))
        window.geometry(f"{width}x{height}+{x}+{y}")
        window.deiconify()
        window.attributes("-topmost", True)
        window.lift()
        try:
            window.grab_set()
            self.holds_grab = True
        except tk.TclError:
            pass  # not yet viewable: the list still works, a press outside it just does not close it
        self.focus_widget.focus_force()

    def _filter(self, *_args) -> None:
        query = self.query.get()
        found = matching(self.values, query)
        # With text typed the best match is highlighted; with none, the value in force is again.
        self.rows.set_items(found, chosen=self.box.get(), cursor=found[0] if query and found else None)

    def pick(self, value: str) -> None:
        box = self.box
        self.close()
        if not box.winfo_exists() or box.instate(["disabled"]):
            return
        now = [str(item) for item in box.tk.splitlist(box.cget("values"))]
        if value not in now:
            return  # the list was refilled while it was open
        box.current(now.index(value))
        box.selection_range(0, "end")
        box.icursor("end")
        box.event_generate("<<ComboboxSelected>>", when="mark")

    def _press(self, event) -> str | None:
        window = self.window
        x, y = window.winfo_rootx(), window.winfo_rooty()
        if x <= event.x_root < x + window.winfo_width() and y <= event.y_root < y + window.winfo_height():
            return None
        self.close()
        return "break"

    def _focus_left(self, _event=None) -> None:
        def check() -> None:
            if self.closed:
                return
            try:
                focus = self.window.focus_get()
            except (KeyError, tk.TclError):
                return
            if focus is None:  # another program has the keyboard
                self.close()

        self.root.after(60, check)  # on the root: the list may be gone before it runs

    def _field_at(self) -> tuple[int, int] | None:
        """Where the field is on screen. None when it is not shown."""
        if not self.box.winfo_exists() or not self.box.winfo_viewable():
            return None
        return self.box.winfo_rootx(), self.box.winfo_rooty()

    def _grab_taken(self) -> bool:
        """Another window holds the pointer now, such as a dialog that opened after this list."""
        try:
            holder = self.root.grab_current()
        except KeyError:  # a window Tkinter has no object for holds it
            return True
        except tk.TclError:
            return False
        return holder is not None and holder is not self.window

    def _watch(self) -> None:
        """A list whose field moved, or left the screen, would hang in the wrong place: close it.
        So would one that a newer dialog has taken the pointer from."""
        if self.closed:
            return
        released = False
        if self.holds_grab:
            try:
                released = self.root.grab_current() is not self.window
            except (KeyError, tk.TclError):
                released = True
        if released or self._field_at() != self.field_at:
            self.close()
        else:
            self.root.after(WATCH_MS, self._watch)

    def close(self) -> None:
        if self.closed:
            return
        taken = self._grab_taken()
        try:
            self.window.grab_release()
            self.window.destroy()  # `_destroyed` does the rest
        except tk.TclError:
            self._forget()
        if not taken and self.box.winfo_exists():
            self.box.focus_set()  # not when a newer dialog has the pointer: its keyboard stays with it

    def _destroyed(self, event) -> None:
        if event.widget is self.window:
            self._forget()

    def _forget(self) -> None:
        """Also runs when the drop-down is destroyed under its open list."""
        if self.closed:
            return
        self.closed = True
        if getattr(self.root, "_hive_open_dropdown", None) is self:
            self.root._hive_open_dropdown = None  # type: ignore[attr-defined]
        if self.give_back is not None:
            try:
                self.give_back()
            except tk.TclError:
                pass  # the app is closing
        previous = self.previous_grab
        if previous is not None and not self._grab_taken():
            try:
                if previous.winfo_exists():
                    previous.grab_set()
            except tk.TclError:
                pass


def open_dropdown(box: ttk.Combobox) -> Popup | None:
    """Post the list of `box`, closing any other that is open."""
    root = box._root()
    current = getattr(root, "_hive_open_dropdown", None)
    if current is not None:
        current.close()
    if not box.winfo_exists() or box.instate(["disabled"]):
        return None
    popup = Popup(box)
    root._hive_open_dropdown = popup  # type: ignore[attr-defined]
    return popup


def install(root: tk.Misc) -> bool:
    """Make every drop-down of this interpreter open a `Popup`. False leaves the stock Tk list in place."""
    root = root._root()
    if getattr(root, "_hive_dropdowns", False):
        return True
    ttk.Style(root)  # ttk's scripts, and the routine to replace, load with its first use
    if not root.tk.call("info", "procs", _POST):
        return False

    def post(path: str) -> None:
        open_dropdown(root.nametowidget(path))

    command = root.register(post)
    root.tk.eval(
        f"proc {_POST} {{cb}} {{\n"
        "    if {[$cb instate disabled]} return\n"
        "    uplevel #0 [$cb cget -postcommand]\n"
        f"    {command} $cb\n"
        "}"
    )
    _open_on_tap(root)
    root._hive_dropdowns = True  # type: ignore[attr-defined]
    return True


def _open_on_tap(root: tk.Misc) -> None:
    """In touch mode a list opens when the finger lifts, so a swipe that starts on the field scrolls."""
    if not root.tk.call("info", "procs", _PRESS):
        return
    held: list[tk.Misc] = []

    def press(path: str, x: str, y: str) -> int:
        held.clear()
        box = root.nametowidget(path)
        if not theme.touch_mode() or box.instate(["disabled"]):
            return 0
        if not box.instate(["readonly"]) and "textarea" in str(box.identify(int(x), int(y))):
            return 0  # a press in text that can be typed places the cursor, as before
        box.focus_set()
        held.append(box)
        return 1

    def release(event) -> None:
        if not held or held.pop() is not event.widget or theme.touch_dragging():
            return
        box = event.widget
        if 0 <= event.x < box.winfo_width() and 0 <= event.y < box.winfo_height():
            box.tk.call(_POST, str(box))

    command = root.register(press)
    root.tk.eval(
        f"rename {_PRESS} {_PRESS}Stock\n"
        f"proc {_PRESS} {{mode w x y}} {{\n"
        f"    if {{[{command} $w $x $y]}} return\n"
        f"    {_PRESS}Stock $mode $w $x $y\n"
        "}"
    )
    root.bind_class("TCombobox", "<ButtonRelease-1>", release, add="+")
