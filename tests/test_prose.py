"""Reading text: numbered steps, set line spacing, and a height that follows the width."""

from __future__ import annotations

import tkinter as tk

import pytest


@pytest.fixture
def window():
    from hive_planner.portable_runtime import clear_stale_tk_library_env

    clear_stale_tk_library_env()
    root = tk.Tk()
    root.geometry("600x400+80+80")
    try:
        yield root
    finally:
        root.destroy()


LONG = "Hive copies the extension, pairs it with this Hive, and starts the browser. " * 3


def test_steps_are_numbered_and_a_heading_starts_the_count_again(window) -> None:
    from hive_planner.launcher.prose import Prose

    prose = Prose(window)
    prose.pack(fill="x")
    prose.show([
        ("heading", "First"), ("step", "One."), ("step", "Two."), ("note", "A note."),
        ("heading", "Second"), ("step", "Again one."), ("path", "C:/somewhere"), ("step", "Again two."),
    ])
    assert prose.plain_text().splitlines() == [
        "First", "1. One.", "2. Two.", "A note.", "Second", "1. Again one.", "C:/somewhere", "2. Again two.",
    ]


def test_an_unknown_style_is_refused_and_empty_paragraphs_are_dropped(window) -> None:
    from hive_planner.launcher.prose import Prose

    prose = Prose(window)
    with pytest.raises(ValueError, match="unknown prose style"):
        prose.show([("shout", "No.")])
    prose.show([("body", "Kept."), ("note", "")])
    assert prose.blocks() == [("body", "Kept.")]


def test_the_height_follows_the_text_and_the_width(window) -> None:
    from hive_planner.launcher.prose import FIT_EVENT, Prose

    fits: list[int] = []
    window.bind(FIT_EVENT, lambda _event: fits.append(1), add="+")
    prose = Prose(window)
    prose.pack(fill="x")
    prose.show([("body", LONG.strip())])
    window.update()
    wide = prose.winfo_height()
    assert wide == prose.content_height() > 20
    assert fits  # the window is told, so it can grow

    window.geometry("300x400")
    window.update()
    narrow = prose.winfo_height()
    assert narrow > wide  # more lines at half the width
    assert narrow == prose.content_height()

    prose.show([("body", "Short.")])
    window.update()
    assert prose.winfo_height() < wide

    prose.show([])
    window.update()
    assert prose.winfo_height() == 1  # nothing to show takes no room


def test_the_text_cannot_be_typed_into_but_can_be_selected(window) -> None:
    from hive_planner.launcher.prose import Prose

    prose = Prose(window)
    prose.pack(fill="x")
    prose.show([("path", "C:/a/folder")])
    window.update()
    text = prose._text
    assert str(text.cget("state")) == "disabled"
    text.tag_add("sel", "1.0", "end-1c")
    assert text.get("sel.first", "sel.last") == "C:/a/folder"
