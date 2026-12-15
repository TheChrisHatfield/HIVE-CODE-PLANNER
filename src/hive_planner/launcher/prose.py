"""Read-only wrapped text with set line spacing, as tall as its content.

A ``tk.Label`` cannot set the space between wrapped lines, so a paragraph in one reads
cramped. A ``tk.Text`` can. ``Prose`` wraps one: it shows short procedures (a lead, numbered
steps, notes) at a readable size, and resizes itself to fit whatever width it is given.
The text can be selected and copied.
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Iterable

from hive_planner.launcher.settings_layout import px
from hive_planner.launcher.theme import COLORS

PROSE_FONT = ("Segoe UI", 11)
PROSE_FONT_BOLD = ("Segoe UI", 11, "bold")
PROSE_FONT_CODE = ("Consolas", 10)

# Sent to the Prose (and so to its window) each time its height changes.
FIT_EVENT = "<<ProseFit>>"

STYLES = ("heading", "body", "step", "note", "path")


class Prose(tk.Frame):
    """Paragraphs in named styles. ``show`` replaces the content.

    Styles: ``heading`` (bold, space above), ``body``, ``step`` (numbered by ``show``, with a
    hanging indent), ``note`` (muted) and ``path`` (fixed-width, for a folder or an address).
    """

    def __init__(self, parent: tk.Misc, *, bg: str | None = None) -> None:
        surface = bg or COLORS["card"]
        super().__init__(parent, bg=surface, height=1)
        self.pack_propagate(False)  # the height is set from the text, not asked for by it
        self._height = 0
        self._blocks: list[tuple[str, str]] = []
        text = tk.Text(
            self, wrap="word", font=PROSE_FONT, bg=surface, fg=COLORS["fg"],
            relief="flat", bd=0, highlightthickness=0, padx=px(self, 3), pady=0,  # in line with a card title
            width=1, height=1, cursor="arrow", takefocus=0,
            selectbackground=COLORS["primary_light"], selectforeground=COLORS["fg"],
            inactiveselectbackground=COLORS["secondary"],
        )
        text.pack(fill="both", expand=True)
        self._text = text
        gap, indent = px(self, 5), px(self, 24)
        text.tag_configure("heading", font=PROSE_FONT_BOLD, spacing1=px(self, 10), spacing2=gap, spacing3=px(self, 4))
        text.tag_configure("body", spacing2=gap, spacing3=px(self, 8))
        text.tag_configure("step", tabs=(indent,), lmargin2=indent, spacing2=gap, spacing3=px(self, 7))
        text.tag_configure("note", foreground=COLORS["muted"], spacing2=gap, spacing3=px(self, 6))
        text.tag_configure(
            "path", font=PROSE_FONT_CODE, background=COLORS["bg"], lmargin1=indent, lmargin2=indent,
            spacing1=px(self, 2), spacing2=px(self, 3), spacing3=px(self, 9),
        )
        text.configure(state="disabled")
        text.bind("<Configure>", self._fit, add="+")
        # A drag that selects text must not scroll the few pixels of slack out of view.
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>", "<B1-Leave>"):
            text.bind(sequence, lambda _event: "break")

    def show(self, blocks: Iterable[tuple[str, str]]) -> None:
        """Replace the content with (style, text) paragraphs. Steps are numbered in order.

        A heading starts the numbering again, so two procedures can share one Prose.
        """
        self._blocks = [(style, words) for style, words in blocks if words]
        for style, _words in self._blocks:
            if style not in STYLES:
                raise ValueError(f"unknown prose style: {style!r}")
        text = self._text
        text.configure(state="normal")
        text.delete("1.0", "end")
        number = 0
        for index, (style, words) in enumerate(self._blocks):
            if style == "heading":
                number = 0
            if style == "step":
                number += 1
                words = f"{number}.\t{words}"
            text.insert("end", words + ("\n" if index < len(self._blocks) - 1 else ""), (style,))
        text.configure(state="disabled")
        text.yview_moveto(0)
        self._fit()

    def plain_text(self) -> str:
        """The shown text, one paragraph per line (steps carry their numbers)."""
        return self._text.get("1.0", "end-1c").replace("\t", " ")

    def blocks(self) -> list[tuple[str, str]]:
        return list(self._blocks)

    def content_height(self) -> int:
        """The height in pixels the text needs at its present width."""
        if not self._blocks:
            return 1
        counted = self._text.count("1.0", "end", "update", "ypixels")  # an int or a 1-tuple, by Python version
        return max(1, int(counted[0] if isinstance(counted, tuple) else counted or 0))

    def _fit(self, _event: tk.Event | None = None) -> None:
        if self._text.winfo_width() <= 1:  # not laid out yet; <Configure> calls this again
            return
        height = self.content_height()
        if height != self._height:
            self._height = height
            self.configure(height=max(1, height))
            self.event_generate(FIT_EVENT)
