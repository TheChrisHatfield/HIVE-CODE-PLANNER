"""Large drop-down lists, search by name, and retiring features (launcher-shell-style R20-R22)."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

from hive_planner.config import RepoPaths
from hive_planner.launcher import dropdown, theme
from hive_planner.portable_runtime import clear_stale_tk_library_env
from hive_planner.spec_drift import RETIRED_FEATURES_PATH, retired_features, set_feature_retired, visible_features

NAMES = ["Voice_Bot", "bug-hunt", "controls-cards", "controls-execute", "gpu-router", "hive-desktop-v1",
         "implementation-loop", "launcher-shell-style", "pager_system", "strata-voice"]


@pytest.fixture()
def root():
    clear_stale_tk_library_env()
    window = tk.Tk()
    window.geometry("600x400+100+100")
    theme.set_touch_mode(window, False)
    theme.apply_ttk_style(window)
    assert dropdown.install(window)
    errors: list[str] = []
    window.report_callback_exception = lambda *info: errors.append(str(info[1]))
    window.tk.createcommand("bgerror", errors.append)
    try:
        yield window
        assert errors == []
    finally:
        theme.set_touch_mode(window, False)
        window.destroy()


def _box(root, values, **options) -> ttk.Combobox:
    box = ttk.Combobox(root, values=values, state="readonly", **options)
    box.pack()
    root.update()
    return box


def _open(box) -> dropdown.Popup:
    box.tk.call("ttk::combobox::Post", box)  # what a press on the field runs
    box.update()
    popup = getattr(box._root(), "_hive_open_dropdown", None)
    assert popup is not None
    return popup


def _tap(rows: dropdown.ChoiceList, index: int, *, release_at: int | None = None) -> None:
    rows.update()
    canvas = rows.canvas

    def y_of(row: int) -> int:
        return int(row * rows.row_height + rows.row_height / 2 - canvas.canvasy(0))

    canvas.event_generate("<ButtonPress-1>", x=30, y=y_of(index))
    # `state` says button 1 was down: without it Tk keeps sending later clicks to this canvas.
    canvas.event_generate("<ButtonRelease-1>", x=30, y=y_of(index if release_at is None else release_at), state=0x100)


def test_names_match_by_start_then_word_then_inside() -> None:
    values = ["voice-tools", "Voice_Bot", "HIVE_VOICE_BOT_MEM", "strata-voice", "invoices"]

    assert dropdown.matching(values, "voice") == [
        "voice-tools", "Voice_Bot", "HIVE_VOICE_BOT_MEM", "strata-voice", "invoices",
    ]
    assert dropdown.matching(values, "VOICE BOT") == ["Voice_Bot", "HIVE_VOICE_BOT_MEM"]
    assert dropdown.matching(values, "  ") == values
    assert dropdown.matching(values, "zzz") == []


def test_a_tap_on_a_row_chooses_it_and_tells_the_drop_down(root) -> None:
    box = _box(root, NAMES)
    said: list[str] = []
    box.bind("<<ComboboxSelected>>", lambda _e: said.append(box.get()))
    popup = _open(box)

    _tap(popup.rows, 2)
    root.update()

    assert box.get() == "controls-cards"
    assert said == ["controls-cards"]
    assert popup.closed and not popup.window.winfo_exists()


def test_a_press_that_ends_on_another_row_chooses_nothing(root) -> None:
    box = _box(root, NAMES)
    popup = _open(box)

    _tap(popup.rows, 1, release_at=3)

    assert box.get() == "" and not popup.closed
    popup.close()


def test_typing_narrows_the_list_and_enter_picks_the_top_match(root) -> None:
    box = _box(root, NAMES)
    popup = _open(box)

    popup.query.set("pag")
    assert popup.rows.items == ["pager_system"]
    popup.focus_widget.event_generate("<Return>")
    root.update()

    assert box.get() == "pager_system" and popup.closed


def test_tab_completes_the_name_being_typed(root) -> None:
    popup = _open(_box(root, NAMES))

    popup.query.set("laun")
    popup.focus_widget.event_generate("<Tab>")

    assert popup.query.get() == "launcher-shell-style"
    popup.close()


def test_a_short_list_has_no_search_field(root) -> None:
    popup = _open(_box(root, ["all", "any"]))

    assert popup.focus_widget is popup.rows.canvas
    popup.focus_widget.event_generate("<Down>")
    popup.focus_widget.event_generate("<Return>")
    root.update()

    assert popup.box.get() == "any"


def test_the_post_command_runs_first_and_a_disabled_drop_down_opens_nothing(root) -> None:
    box = _box(root, [])
    box.configure(postcommand=lambda: box.configure(values=["fresh"]))

    popup = _open(box)
    assert popup.rows.items == ["fresh"]
    popup.close()

    box.configure(state="disabled")
    box.tk.call("ttk::combobox::Post", box)
    assert getattr(root, "_hive_open_dropdown", None) is None


def test_escape_closes_without_a_change_and_a_dialog_gets_its_grab_back(root) -> None:
    dialog = tk.Toplevel(root)
    box = ttk.Combobox(dialog, values=NAMES, state="readonly")
    box.pack()
    box.set("bug-hunt")
    dialog.update()
    dialog.grab_set()
    popup = _open(box)
    assert str(popup.window.grab_current()) == str(popup.window)

    for _ in range(20):  # another program can hold the keyboard for a moment, and then no key arrives
        popup.focus_widget.focus_force()
        root.update()
        popup.focus_widget.event_generate("<Escape>")  # the key arrives at the search field
        root.update()
        if popup.closed:
            break

    assert popup.closed and box.get() == "bug-hunt"
    assert str(dialog.grab_current()) == str(dialog)


def test_destroying_the_drop_down_takes_its_list_with_it(root) -> None:
    box = _box(root, NAMES)
    popup = _open(box)

    box.destroy()
    root.update()

    assert popup.closed and getattr(root, "_hive_open_dropdown", None) is None


@pytest.mark.parametrize(("touch", "height"), [(False, 36), (True, 48)])
def test_rows_and_field_are_large_enough(root, touch: bool, height: int) -> None:
    theme.set_touch_mode(root, touch)
    box = _box(root, NAMES)
    popup = _open(box)

    assert popup.rows.row_height >= height
    assert popup.rows.font[1] == (13 if touch else 11)
    assert str(box.cget("font")).endswith("12" if touch else "11")
    popup.close()


def test_the_list_stays_on_the_screen(root) -> None:
    root.geometry(f"300x120+50+{root.winfo_screenheight() - 200}")
    popup = _open(_box(root, NAMES * 1))
    popup.window.update()

    assert popup.window.winfo_rooty() + popup.window.winfo_height() <= root.winfo_screenheight()
    popup.close()


# -- retiring features (R22) ------------------------------------------------------


def _project(tmp_path: Path, *features: str) -> RepoPaths:
    (tmp_path / "AGENTS.md").write_text(
        "# AGENTS\n\n## Active feature\n\n- **alpha** — listed lane.\n- **beta** — listed lane.\n",
        encoding="utf-8",
    )
    for name in features:
        (tmp_path / "docs" / "specs" / name).mkdir(parents=True)
    return RepoPaths(root=tmp_path)


def test_retiring_hides_a_feature_and_restoring_brings_it_back(tmp_path: Path) -> None:
    paths = _project(tmp_path, "alpha", "beta", "old-one")
    agents = (tmp_path / "AGENTS.md").read_bytes()

    assert set_feature_retired(paths, "old-one", True).repaired
    assert retired_features(paths) == ["old-one"]
    assert visible_features(["alpha", "beta", "old-one"], retired_features(paths)) == ["alpha", "beta"]
    assert visible_features(["alpha", "old-one"], ["old-one"], keep="old-one") == ["alpha", "old-one"]
    assert (tmp_path / "docs" / "specs" / "old-one").is_dir()
    assert (tmp_path / "AGENTS.md").read_bytes() == agents

    assert set_feature_retired(paths, "old-one", False).repaired
    assert retired_features(paths) == []


def test_the_active_feature_cannot_be_retired(tmp_path: Path) -> None:
    paths = _project(tmp_path, "alpha")

    result = set_feature_retired(paths, "alpha", True)

    assert not result.repaired and "active" in result.detail
    assert not (tmp_path / RETIRED_FEATURES_PATH).exists()


def test_a_damaged_retired_file_hides_nothing_and_is_not_overwritten(tmp_path: Path) -> None:
    paths = _project(tmp_path, "beta")
    target = tmp_path / RETIRED_FEATURES_PATH
    target.parent.mkdir(parents=True)
    target.write_text("{not json", encoding="utf-8")

    assert retired_features(paths) == []
    assert not set_feature_retired(paths, "beta", True).repaired
    assert target.read_text(encoding="utf-8") == "{not json"


@pytest.fixture()
def features_dialog(tmp_path: Path, monkeypatch):
    """The real Features dialog of a whole launcher, on a small project."""
    from hive_planner.launcher import app as appmod

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setattr("hive_planner.launcher.config.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.runtime_paths.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.launcher.agent_control.start_agent_control", lambda _app: None)
    monkeypatch.setattr(
        "hive_planner.launcher.voice_panel_controller.VoicePanelController.prestart_moshi", lambda _self: None,
    )
    project = tmp_path / "proj"
    project.mkdir()
    paths = _project(project, "alpha", "beta", "gamma", "old-one")
    monkeypatch.setattr(appmod.HivePlannerApp, "_active_linked_root", lambda _self: project)
    clear_stale_tk_library_env()
    window = tk.Tk()
    try:
        window.geometry("1200x800+100+100")
        instance = appmod.HivePlannerApp(window)
        window.update()
        instance._on_features()
        window.update()
        dialog = [c for c in window.winfo_children() if isinstance(c, tk.Toplevel) and c.title() == "Features"][-1]
        yield dialog, paths
    finally:
        for child in list(window.winfo_children()):
            if isinstance(child, tk.Toplevel):
                child.destroy()
        theme.set_touch_mode(window, False)
        window.destroy()


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def _field(dialog):
    return next(w for w in _walk(dialog) if str(w).endswith("feature_field"))


def _until(widget, ready) -> None:
    """Run the event loop until `ready` says so. A window that has to grow takes a while on a busy machine."""
    for _ in range(100):
        if ready():
            return
        _wait(widget, 50)
    assert ready()


def _open_list(dialog) -> None:
    """Open the Features list, as a tap on its field does."""
    rows = next(w for w in _walk(dialog) if isinstance(w, dropdown.ChoiceList))
    if not rows.winfo_ismapped():
        _field(dialog).event_generate("<ButtonRelease-1>", x=20, y=10)
    _until(dialog, rows.winfo_ismapped)


def _parts(dialog, *, opened: bool = True):
    if opened:
        _open_list(dialog)
    rows = next(w for w in _walk(dialog) if isinstance(w, dropdown.ChoiceList))
    search = next(w for w in _walk(dialog) if isinstance(w, tk.Entry))
    buttons = {str(w.cget("text")): w for w in _walk(dialog) if isinstance(w, ttk.Button)}
    show = next(w for w in _walk(dialog) if isinstance(w, tk.Checkbutton))
    return rows, search, buttons, show


def test_the_features_dialog_searches_retires_and_restores(features_dialog) -> None:
    dialog, paths = features_dialog
    rows, search, buttons, show = _parts(dialog)
    assert rows.items == ["alpha", "beta", "gamma", "old-one"]
    assert rows.current() == "alpha" and rows.notes["alpha"] == "active"
    assert str(buttons["Retire"].cget("state")) == "disabled"  # the active feature stays

    search.insert(0, "old")
    dialog.update()
    assert rows.items == ["old-one"]
    buttons["Retire"].invoke()
    dialog.update()
    assert retired_features(paths) == ["old-one"]
    assert rows.items == []

    search.delete(0, "end")
    dialog.update()
    assert rows.items == ["alpha", "beta", "gamma"]

    show.invoke()
    dialog.update()
    assert rows.notes["old-one"] == "retired"
    _tap(rows, rows.items.index("old-one"))
    dialog.update()
    assert str(buttons["Retire"].cget("text")) == "Restore"
    buttons["Retire"].invoke()
    dialog.update()
    assert retired_features(paths) == []


def test_set_active_in_the_dialog_takes_the_searched_feature(features_dialog) -> None:
    from hive_planner.spec_drift import parse_active_feature

    dialog, paths = features_dialog
    rows, search, buttons, _show = _parts(dialog)

    search.insert(0, "gam")
    dialog.update()
    buttons["Set active"].invoke()
    dialog.update()

    assert parse_active_feature(paths) == "gamma"
    assert search.get() == "" and rows.current() == "gamma"


def test_the_dialog_opens_with_its_list_closed(features_dialog) -> None:
    dialog, _paths = features_dialog
    rows, search, _buttons, _show = _parts(dialog, opened=False)
    _wait(dialog, 500)
    short = dialog.winfo_height()

    assert not rows.winfo_ismapped() and not search.winfo_ismapped()
    assert dialog.winfo_width() >= min(dropdown.px(dialog, 680), dialog.winfo_screenwidth() - 80)
    assert dialog.focus_lastfor() is _field(dialog)

    _open_list(dialog)
    _until(dialog, lambda: dialog.winfo_height() > short)
    _until(dialog, lambda: dialog.focus_lastfor() is search)  # Tk moves it once the field is on screen

    _field(dialog).event_generate("<ButtonRelease-1>", x=20, y=10)  # a second tap closes it
    _until(dialog, lambda: not rows.winfo_ismapped() and dialog.winfo_height() == short)


def test_picking_a_row_closes_the_list_and_names_it_in_the_field(features_dialog) -> None:
    dialog, _paths = features_dialog
    rows, _search, _buttons, _show = _parts(dialog)

    _tap(rows, rows.items.index("gamma"))
    dialog.update()

    assert not rows.winfo_ismapped()
    assert any(str(w.cget("text")) == "gamma" for w in _field(dialog).winfo_children())


def test_typing_on_the_closed_field_opens_the_list_and_escape_closes_it(features_dialog) -> None:
    dialog, _paths = features_dialog
    rows, search, _buttons, _show = _parts(dialog, opened=False)
    field = _field(dialog)
    _wait(dialog, 500)
    field.focus_force()
    dialog.update()

    field.event_generate("<Key>", keysym="g")
    _until(dialog, rows.winfo_ismapped)
    assert search.get() == "g" and rows.current() == "gamma"

    search.focus_force()
    dialog.update()
    search.event_generate("<Escape>")
    dialog.update()
    assert not rows.winfo_ismapped() and dialog.winfo_exists()


def test_the_dialog_fits_its_contents(features_dialog) -> None:
    dialog, _paths = features_dialog
    dialog.update()

    assert dialog.winfo_width() >= dialog.winfo_reqwidth()
    assert dialog.winfo_height() >= min(dialog.winfo_reqheight(), dialog.winfo_screenheight() - 120)


# -- as a finger does it -----------------------------------------------------------


def test_pressing_the_field_opens_the_list_and_lifting_off_picks_nothing(root) -> None:
    box = _box(root, NAMES)

    box.event_generate("<ButtonPress-1>", x=10, y=box.winfo_height() // 2)
    root.update()
    popup = getattr(root, "_hive_open_dropdown", None)
    assert popup is not None
    box.event_generate("<ButtonRelease-1>", x=10, y=box.winfo_height() // 2)
    root.update()

    assert not popup.closed and box.get() == ""
    popup.close()


def test_a_touch_drag_scrolls_the_list_and_picks_nothing(root) -> None:
    theme.set_touch_mode(root, True)
    box = _box(root, [f"feature-{n}" for n in range(40)])
    popup = _open(box)
    popup.window.update()
    canvas = popup.rows.canvas
    top = canvas.winfo_rooty()
    before = canvas.yview()[0]

    canvas.event_generate("<ButtonPress-1>", x=30, y=120, rootx=canvas.winfo_rootx() + 30, rooty=top + 120)
    for y in (90, 60, 30):
        canvas.event_generate("<B1-Motion>", x=30, y=y, rootx=canvas.winfo_rootx() + 30, rooty=top + y, state=0x100)
    canvas.event_generate("<ButtonRelease-1>", x=30, y=30, rootx=canvas.winfo_rootx() + 30, rooty=top + 30)
    root.update()

    assert canvas.yview()[0] > before
    assert not popup.closed and box.get() == ""
    popup.close()


def test_a_press_outside_the_list_closes_it(root) -> None:
    box = _box(root, NAMES)
    popup = _open(box)
    popup.window.update()

    popup.window.event_generate("<ButtonPress-1>", x=-50, y=-50, rootx=1, rooty=1)
    root.update()

    assert popup.closed and box.get() == ""


# -- faults found by the review loops ----------------------------------------------


def _wait(root, ms: int = 450) -> None:
    root.after(ms, root.quit)
    root.mainloop()


def test_closing_just_after_focus_moved_raises_nothing(root) -> None:
    popup = _open(_box(root, NAMES))

    popup._focus_left()
    popup.close()
    _wait(root)


def test_the_list_closes_when_its_window_moves(root) -> None:
    popup = _open(_box(root, NAMES))
    _wait(root, 50)

    root.geometry("600x400+260+240")
    _wait(root)

    assert popup.closed


@pytest.mark.parametrize("monitor", [(0, 0, 900, 700), (100, 100, 800, 560)])
def test_the_list_stays_inside_the_monitor_of_its_field(root, monkeypatch, monitor) -> None:
    monkeypatch.setattr(dropdown.popup_placement, "list_monitors", lambda: [monitor])
    root.geometry("300x120+400+420")  # near the lower edge of both
    popup = _open(_box(root, ["y" * 200, *NAMES * 3]))
    popup.window.update()
    left, top, right, bottom = monitor
    win = popup.window

    assert left <= win.winfo_rootx() and win.winfo_rootx() + win.winfo_width() <= right
    assert top <= win.winfo_rooty() and win.winfo_rooty() + win.winfo_height() <= bottom
    popup.close()


def test_a_searchable_list_asks_for_the_keyboard_and_a_short_one_does_not(root) -> None:
    asked: list[object] = []
    root._hive_list_needs_keyboard = asked.append
    short = _box(root, ["all", "any"])
    _open(short).close()
    long = _box(root, NAMES)
    _open(long).close()

    assert asked == [long]


def test_every_odd_label_comes_back_as_it_was(root) -> None:
    odd = ["two words", "open { brace", "close } brace", "back\\slash", "trail\\", "[x]", "$y", 'q"t', ""]
    box = _box(root, odd)
    for value in odd:
        popup = _open(box)
        assert popup.rows.items == odd
        popup.pick(value)
        assert box.get() == value


def test_the_dialog_keeps_its_place_and_its_mark(features_dialog) -> None:
    dialog, paths = features_dialog
    for n in range(20):
        (paths.root / "docs" / "specs" / f"m{n:02d}").mkdir()
    rows, search, buttons, _show = _parts(dialog)
    buttons["Refresh"].invoke()
    dialog.update()
    rows.canvas.yview_moveto(0.4)
    dialog.update()
    at = rows.canvas.canvasy(0)
    name = rows.items[int(at // rows.row_height) + 1]

    _tap(rows, rows.items.index(name))
    dialog.update()
    assert rows.chosen == name
    _open_list(dialog)
    assert rows.canvas.canvasy(0) == at  # a tap does not move the list

    search.focus_force()  # a key goes to the focused widget, and a test window may not have the focus
    dialog.update()
    search.event_generate("<Down>")
    after = rows.items[rows.items.index(name) + 1]
    assert rows.chosen == after  # the arrow keys carry the mark

    buttons["Refresh"].invoke()
    dialog.update()
    assert rows.chosen == after

    place = rows.canvas.canvasy(0)
    next_name = rows.items[rows.items.index(after) + 1]
    buttons["Retire"].invoke()
    dialog.update()
    assert rows.chosen == next_name and rows.canvas.canvasy(0) == place


def test_refresh_keeps_a_pick_made_under_a_search(features_dialog) -> None:
    dialog, _paths = features_dialog
    rows, search, buttons, _show = _parts(dialog)
    search.insert(0, "a")
    dialog.update()
    second = rows.items[1]

    _tap(rows, 1)
    buttons["Refresh"].invoke()
    dialog.update()

    assert rows.chosen == second


@pytest.mark.parametrize("modal", [False, True])
def test_a_dialog_that_opens_over_a_list_closes_it_and_keeps_the_pointer(root, modal: bool) -> None:
    host = tk.Toplevel(root) if modal else root
    box = ttk.Combobox(host, values=NAMES, state="readonly")
    box.pack()
    root.update()
    if modal:
        host.grab_set()
    popup = _open(box)
    newer = tk.Toplevel(root)
    newer.update()
    newer.grab_set()

    _wait(root)

    assert popup.closed
    assert str(root.grab_current()) == str(newer)


def test_tab_lands_on_a_list_that_still_takes_the_keys(root) -> None:
    popup = _open(_box(root, NAMES))
    canvas = popup.rows.canvas
    canvas.focus_force()
    root.update()

    canvas.event_generate("<Down>")
    canvas.event_generate("<Return>")
    root.update()

    assert popup.closed and popup.box.get() == NAMES[1]


def test_rows_grow_with_display_scaling_and_a_long_name_stops_before_its_note(root) -> None:
    was = root.tk.call("tk", "scaling")
    root.tk.call("tk", "scaling", 192 / 72)  # 200% display scaling
    try:
        rows = dropdown.ChoiceList(root, on_pick=lambda _v: None)
        rows.pack(fill="x")
        rows.set_items(["long-" * 60], notes={"long-" * 60: "active"})
        root.update()
        texts = [i for i in rows.canvas.find_all() if rows.canvas.type(i) == "text"]
        name, note = (rows.canvas.bbox(i) for i in texts)

        assert rows.row_height >= 72
        assert rows.canvas.itemcget(texts[0], "text").endswith("\u2026")
        assert name[2] <= note[0]
    finally:
        root.tk.call("tk", "scaling", was)


def test_a_list_of_a_field_scrolled_off_the_screen_stays_on_it(root) -> None:
    root.geometry(f"300x120+100+{root.winfo_vrooty() + root.winfo_vrootheight() + 300}")  # below every monitor
    popup = _open(_box(root, NAMES))
    popup.window.update()
    _left, _top, _right, bottom = popup.screen

    assert popup.window.winfo_rooty() + popup.window.winfo_height() <= bottom
    popup.close()


def test_a_swipe_leaves_the_highlight_where_it_was(root) -> None:
    box = _box(root, NAMES)
    box.set(NAMES[0])
    popup = _open(box)

    _tap(popup.rows, 1, release_at=3)

    assert popup.rows.current() == NAMES[0]
    popup.close()


@pytest.mark.parametrize(
    ("state", "had_it", "given_back"), [("readonly", False, True), ("readonly", True, False), ("normal", False, False)],
)
def test_the_keyboard_goes_back_when_a_read_only_list_closes(root, state: str, had_it: bool, given_back: bool) -> None:
    from types import SimpleNamespace

    from hive_planner.launcher import app as appmod

    typing = SimpleNamespace(active=had_it, ended=False)
    typing.begin = lambda: setattr(typing, "active", True) or True
    typing.end = lambda: setattr(typing, "ended", True)
    hive = SimpleNamespace(_typing=typing, root=root, config=SimpleNamespace(touch_keep_focus=True))
    root._hive_list_needs_keyboard = lambda widget: appmod.HivePlannerApp._on_list_needs_keyboard(hive, widget)
    box = ttk.Combobox(root, values=NAMES, state=state)
    box.pack()
    root.update()

    _open(box).pick(NAMES[2])

    assert typing.ended is given_back


def test_the_dialog_highlight_does_not_follow_a_passing_pointer(features_dialog) -> None:
    dialog, _paths = features_dialog
    rows, _search, _buttons, _show = _parts(dialog)

    # Tk does not deliver a made-up pointer movement here, so the binding itself is what is checked.
    assert not rows.canvas.bind("<Motion>")


def test_a_feature_added_during_a_search_is_shown_and_marked(features_dialog) -> None:
    dialog, _paths = features_dialog
    rows, search, buttons, _show = _parts(dialog)
    new_name = [w for w in _walk(dialog) if isinstance(w, tk.Entry)][1]

    search.insert(0, "old")
    new_name.insert(0, "brand-new")
    buttons["Add feature"].invoke()
    dialog.update()

    assert search.get() == "" and rows.chosen == "brand-new"


def _scrolling_page(root) -> tuple[tk.Canvas, ttk.Combobox]:
    """A page longer than its window, with a drop-down on it."""
    theme.set_touch_mode(root, True)
    theme.apply_ttk_style(root)
    canvas = tk.Canvas(root, height=200)
    canvas.pack(fill="both", expand=True)
    page = tk.Frame(canvas, width=300, height=900)
    canvas.create_window(0, 0, window=page, anchor="nw")
    canvas.configure(scrollregion=(0, 0, 300, 900))
    theme.bind_mousewheel(canvas)
    box = ttk.Combobox(page, values=NAMES, state="readonly")
    box.place(x=10, y=100, width=200, height=40)
    root.update()
    canvas.event_generate("<Enter>")  # registers the page as what a drag scrolls
    return canvas, box


def _finger(box, sequence: str, y: int) -> None:
    box.event_generate(sequence, x=60, y=y, rootx=box.winfo_rootx() + 60, rooty=box.winfo_rooty() + y,
                       state=0x100 if "Motion" in sequence else 0)


def test_a_swipe_that_starts_on_a_drop_down_scrolls_the_page(root) -> None:
    canvas, box = _scrolling_page(root)

    _finger(box, "<ButtonPress-1>", 20)
    for y in (0, -30, -60):
        _finger(box, "<B1-Motion>", y)
    _finger(box, "<ButtonRelease-1>", -60)
    root.update()

    assert canvas.yview()[0] > 0
    assert getattr(root, "_hive_open_dropdown", None) is None


def test_in_touch_mode_a_list_opens_when_the_finger_lifts(root) -> None:
    _canvas, box = _scrolling_page(root)

    _finger(box, "<ButtonPress-1>", 20)
    root.update()
    assert getattr(root, "_hive_open_dropdown", None) is None
    _finger(box, "<ButtonRelease-1>", 20)
    root.update()

    popup = root._hive_open_dropdown
    assert popup is not None and popup.box is box
    popup.close()
