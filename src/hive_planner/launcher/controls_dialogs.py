"""The panel's two dialogs: a question with named buttons, and a name to type (controls-cards R14).

Both are modal. Esc and closing the window cancel, and Cancel changes nothing.
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable

from hive_planner.launcher.theme import (
    COLORS,
    FONT,
    FONT_SECTION,
    primary_button,
    secondary_button,
)


def _modal(app, title: str) -> tuple[tk.Toplevel, tk.Frame]:
    dialog = app._dialog()
    dialog.title(title)
    dialog.configure(bg=COLORS["bg"])
    dialog.transient(app.root)
    dialog.resizable(False, False)
    body = tk.Frame(dialog, bg=COLORS["bg"])
    body.pack(fill="both", expand=True, padx=18, pady=16)
    tk.Label(body, text=title, font=FONT_SECTION, bg=COLORS["bg"], fg=COLORS["fg"],
             anchor="w", justify="left", wraplength=380).pack(fill="x")
    return dialog, body


def _show(app, dialog: tk.Toplevel, focus: tk.Misc) -> None:
    dialog.bind("<Escape>", lambda _e: dialog.destroy())
    dialog.bind("<Return>", lambda e: e.widget.invoke() if e.widget.winfo_class() == "TButton" else None)
    dialog.update_idletasks()
    x = app.root.winfo_rootx() + max(0, (app.root.winfo_width() - dialog.winfo_reqwidth()) // 2)
    y = app.root.winfo_rooty() + max(0, (app.root.winfo_height() - dialog.winfo_reqheight()) // 3)
    dialog.geometry(f"+{x}+{y}")
    dialog.grab_set()
    focus.focus_set()
    app.root.wait_window(dialog)


def ask(app, title: str, text: str, button: str, cancel: str = "Cancel") -> bool:
    """True only when the named button was pressed."""
    dialog, body = _modal(app, title)
    tk.Label(body, text=text, font=FONT, bg=COLORS["bg"], fg=COLORS["fg"], anchor="w",
             justify="left", wraplength=380).pack(fill="x", pady=(8, 14))
    row = tk.Frame(body, bg=COLORS["bg"])
    row.pack(anchor="e")
    answer = {"yes": False}

    def yes() -> None:
        answer["yes"] = True
        dialog.destroy()

    keep = secondary_button(row, cancel, dialog.destroy)
    primary_button(row, button, yes)
    _show(app, dialog, keep)  # Enter does not agree to anything until the user moves to the button
    return answer["yes"]


def ask_name(app, title: str, instruction: bool = False,
             keep: Callable[[str, str], str | None] | None = None) -> tuple[str, str] | None:
    """A name, and for an own step what the chat should do. None when cancelled.

    `keep` stores the answer and returns why it could not; the dialog then stays open with what was typed."""
    dialog, body = _modal(app, title)
    values: dict[str, tk.StringVar] = {}
    fields = [("name", "Name")] + ([("text", "What should the chat do?")] if instruction else [])
    first: tk.Entry | None = None
    for key, label in fields:
        tk.Label(body, text=label, font=FONT, bg=COLORS["bg"], fg=COLORS["fg"], anchor="w").pack(fill="x", pady=(10, 2))
        values[key] = tk.StringVar(master=dialog)
        entry = tk.Entry(body, textvariable=values[key], font=FONT, width=46)
        entry.pack(fill="x", ipady=6)
        first = first or entry
    result: list[tuple[str, str]] = []

    def save(_event=None) -> None:
        name = values["name"].get().strip()
        text = values["text"].get().strip() if instruction else ""
        if not name or (instruction and not text):
            wrong.configure(text="Fill in the name and what the chat should do." if instruction else "Type a name.")
            return
        refused = keep(name, text) if keep else None
        if refused:
            wrong.configure(text=refused)
            return
        result.append((name, text))
        dialog.destroy()

    wrong = tk.Label(body, text="", font=FONT, bg=COLORS["bg"], fg=COLORS["error"], anchor="w",
                     justify="left", wraplength=380)
    wrong.pack(fill="x", pady=(6, 0))
    row = tk.Frame(body, bg=COLORS["bg"])
    row.pack(anchor="e", pady=(8, 0))
    secondary_button(row, "Cancel", dialog.destroy)
    primary_button(row, "Save", save)
    for entry in body.winfo_children():
        if isinstance(entry, tk.Entry):
            entry.bind("<Return>", save)
    _show(app, dialog, first)
    return result[0] if result else None
