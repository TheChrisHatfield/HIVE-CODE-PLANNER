"""The workspace switcher's pure part: one row per folder, the active one marked."""

from pathlib import Path

from hive_planner.launcher import workspace_switcher as ws


def test_rows_dedupe_and_mark_active(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    shown = ws.rows([("a.code-workspace", a), ("x", None), (str(a), a), (str(b), b)], b)
    assert [r["name"] for r in shown] == ["a", "b"]
    assert [r["active"] for r in shown] == [False, True]
    assert shown[0]["entry"] == "a.code-workspace"


def test_rows_flag_missing_folder(tmp_path):
    shown = ws.rows([("gone", tmp_path / "gone")], None)
    assert shown[0]["exists"] is False and shown[0]["active"] is False


def test_describe_without_pager(tmp_path):
    assert ws.describe(tmp_path) == "no pager here"
    assert ws.describe(Path(tmp_path / "nope")) == "folder is gone"


def _switcher(tmp_path, count=3, made=None):
    import tkinter as tk

    import pytest

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    entries = []
    for i in range(count):
        folder = tmp_path / f"r{i}"
        folder.mkdir()
        entries.append((str(folder), folder))
    active = [entries[0][1] if entries else None]

    def make_active(entry):
        (made if made is not None else []).append(entry)
        active[0] = Path(entry)

    return root, ws.WorkspaceSwitcher(root, lambda: entries, lambda: active[0], make_active,
                                      lambda f: None, lambda: "reset"), entries


def test_step_wraps_pick_and_wheel(tmp_path):
    root, sw, _ = _switcher(tmp_path)
    try:
        assert sw.toggle(None) and sw.index == 0  # opens on the active workspace
        sw.step(-1)
        assert sw.index == 2  # wraps backwards
        sw.step(1)
        assert sw.index == 0
        sw.pick(2)
        sw.pick(9)  # out of range is ignored
        assert sw.index == 2

        class Wheel:
            delta = -120

        sw._on_wheel(Wheel)
        assert sw.index == 0  # one notch down is one step on
        assert sw.toggle(None) is False  # the second tap closes it
    finally:
        root.destroy()


def test_set_active_follows_the_picked_workspace(tmp_path):
    made: list = []
    root, sw, entries = _switcher(tmp_path, made=made)
    try:
        sw.toggle(None)
        sw.pick(1)
        sw.on_make_active(sw._shown[sw.index])
        assert made == [entries[1][0]]
        assert sw._shown[1]["active"] and sw.index == 1
    finally:
        root.destroy()


def test_empty_list_and_tall_list_do_not_break(tmp_path):
    root, sw, _ = _switcher(tmp_path, count=0)
    try:
        sw.toggle(None)
        sw.step(1)
        sw.pick(0)
        assert sw._shown == []
    finally:
        root.destroy()
    (tmp_path / "tall").mkdir()
    root, sw, _ = _switcher(tmp_path / "tall", count=20)
    try:
        sw.toggle(None)
        sw.win.update_idletasks()
        assert sw.win.winfo_reqheight() < 600  # the list scrolls inside a capped band
    finally:
        root.destroy()
