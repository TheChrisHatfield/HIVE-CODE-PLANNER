"""The `ui.*` actions: see a widget, press it, set a field, keep the dialogs and the errors."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from types import SimpleNamespace

import pytest

from hive_planner.launcher import agent_control, ui_probe


@pytest.fixture()
def app():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.geometry("300x200")
    seen = {"pressed": 0}
    entry_var = tk.StringVar(master=root, value="5")

    def press() -> None:
        seen["pressed"] += 1
        seen["answer"] = messagebox.askyesno("Pager", "Start?")

    ttk.Button(root, text="Create team", command=press).pack()
    tk.Entry(root, textvariable=entry_var).pack()
    root.update()
    saved = (ui_probe._installed, {n: getattr(messagebox, n) for n in ui_probe._YES}, root.report_callback_exception)
    ui_probe._installed = False
    ui_probe._dialogs.clear()
    ui_probe._errors.clear()
    ui_probe._policy["mode"] = "off"
    yield SimpleNamespace(root=root, seen=seen)
    ui_probe._installed = saved[0]
    for name, fn in saved[1].items():
        setattr(messagebox, name, fn)
    root.destroy()


def call(app, action, **args):
    return agent_control._dispatch_on_ui(app, action, args)


def test_actions_are_listed():
    for name in ("ui.tree", "ui.read", "ui.click", "ui.set", "ui.dialogs", "ui.errors"):
        assert name in agent_control.ACTIONS


def test_tree_and_read_show_text_and_value(app):
    texts = {w.get("text") for w in call(app, "ui.tree")["widgets"]}
    assert "Create team" in texts
    entry = call(app, "ui.read", kind="Entry")["widgets"][0]
    assert entry["value"] == "5"


def test_click_answers_the_dialog_and_records_it(app):
    call(app, "ui.dialogs", policy="auto_yes")
    pressed = call(app, "ui.click", text="Create team")
    assert pressed["ok"] and pressed["new_dialogs"] == 1
    assert app.seen["pressed"] == 1 and app.seen["answer"] is True
    shown = call(app, "ui.dialogs")["dialogs"]
    assert shown[0]["title"] == "Pager" and shown[0]["answered"] is True


def test_no_answer_policy(app):
    call(app, "ui.dialogs", policy="auto_no")
    call(app, "ui.click", text="Create team")
    assert app.seen["answer"] is False


def test_set_then_read(app):
    assert call(app, "ui.set", kind="Entry", value="7")["ok"]
    assert call(app, "ui.read", kind="Entry")["widgets"][0]["value"] == "7"


def test_missing_widget_and_disabled_button(app):
    assert call(app, "ui.click", text="Nope")["error"] == "no_such_widget"
    button = app.root.nametowidget(call(app, "ui.read", text="Create team")["widgets"][0]["path"])
    button.state(["disabled"])
    assert call(app, "ui.click", text="Create team")["error"] == "widget_disabled"


def test_callback_errors_are_kept(app):
    call(app, "ui.errors")  # installs
    app.root.after(0, lambda: 1 / 0)
    app.root.update()
    app.root.after(10)
    app.root.update()
    assert "ZeroDivisionError" in call(app, "ui.errors")["errors"][0]["error"]


def test_regions_tabs_and_state(app):
    nb = ttk.Notebook(app.root)
    nb.pack()
    for name in ("Home", "Settings"):
        frame = tk.Frame(nb)
        ttk.Label(frame, text=f"in {name}").pack()
        nb.add(frame, text=name)
    app.notebook, app.flag = nb, True
    app.root.update()
    assert {"window", "home", "settings"} <= set(call(app, "ui.regions")["regions"])
    assert call(app, "ui.tab", name="Settings")["selected_tab"] == "Settings"
    assert call(app, "ui.tab", name="Nope")["error"] == "no_such_tab"
    app.root.update()
    inside = call(app, "ui.read", region="settings", text="in Settings")
    assert inside["count"] == 1
    assert call(app, "ui.read", region="nowhere", text="x")["error"].startswith("no region")
    assert call(app, "ui.state")["attributes"]["flag"] is True


# -- ui.diag: nested panel diagnostics ---------------------------------------------------------------------------


def test_diag_lists_the_panel_names_and_is_unrecorded():
    from hive_planner.launcher import inspect_ring, ui_diag

    assert "ui.diag" in agent_control.ACTIONS and "ui.diag" in inspect_ring.UNRECORDED_ACTIONS
    listed = ui_diag.names()
    # every dashboard tab Hive builds has a part, so a new issue there can be asked about
    assert {"home", "controls", "projects"} <= set(listed)
    assert {"controls.chat", "controls.blocks", "home.groups", "home.projects"} <= set(listed)


def test_diag_nests_and_isolates_a_broken_part(app):
    from hive_planner.launcher import ui_diag

    ui_diag.register("zz", lambda a: {"top": 1}, "test")
    ui_diag.register("zz.ok", lambda a: {"fine": True})
    ui_diag.register("zz.bad", lambda a: 1 / 0)
    try:
        assert call(app, "ui.diag")["names"]["zz"] == "test"
        shallow = call(app, "ui.diag", name="zz")
        assert shallow["data"] == {"top": 1} and shallow["children"] == ["zz.bad", "zz.ok"]
        deep = call(app, "ui.diag", name="ZZ", deep=True)["children"]
        assert deep["zz.ok"]["data"] == {"fine": True}
        assert deep["zz.bad"]["ok"] is False and "ZeroDivisionError" in deep["zz.bad"]["error"]
        missing = call(app, "ui.diag", name="zz.nope")
        assert missing["error"] == "no_such_diag" and missing["ok"] is False
        with pytest.raises(ValueError):
            ui_diag.register("a..b", lambda a: {})
    finally:
        for name in ("zz", "zz.ok", "zz.bad"):
            ui_diag.unregister(name)


def test_builtin_parts_read_a_bare_app(app, tmp_path):
    """No deck built, no config: each part says so instead of failing."""
    assert call(app, "ui.diag", name="controls.blocks")["data"] == {"built": False}
    assert call(app, "ui.diag", name="controls", deep=True)["children"]["controls.chat"]["data"] == {"built": False}
    gone = tmp_path / "gone"
    app.config = SimpleNamespace(active_project=str(tmp_path), recent_projects=[str(tmp_path), str(gone)],
                                 home_action_groups=None)
    projects = call(app, "ui.diag", name="home.projects")["data"]
    assert projects["missing"] == [str(gone)] and projects["active"]["exists"] is True
    groups = call(app, "ui.diag", name="home.groups")
    assert groups["ok"] and groups["data"]["groups"]
