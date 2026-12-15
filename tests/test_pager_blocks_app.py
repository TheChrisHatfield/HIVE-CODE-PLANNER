"""pager_system R123 in the whole launcher: saved pager blocks come up folded, and `+` and `✕` keep the config."""

from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    from hive_planner.launcher import app as appmod
    from hive_planner.launcher import theme
    from hive_planner.portable_runtime import clear_stale_tk_library_env

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    monkeypatch.setattr("hive_planner.launcher.config.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.runtime_paths.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.launcher.agent_control.start_agent_control", lambda _app: None)
    monkeypatch.setattr(
        "hive_planner.launcher.voice_panel_controller.VoicePanelController.prestart_moshi",
        lambda _self: None,
    )
    active = tmp_path / "active"
    saved_a, saved_b, new_one = tmp_path / "site", tmp_path / "api", tmp_path / "docs"
    for folder in (active, saved_a, saved_b, new_one):
        folder.mkdir()
    (cfg_dir / "config.json").write_text(
        json.dumps({"onboarding_complete": True, "pager_folders": [str(saved_a), str(saved_b)]}), encoding="utf-8")
    monkeypatch.setattr(appmod.HivePlannerApp, "_active_linked_root", lambda _self: active)
    clear_stale_tk_library_env()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no Tk: {exc}")
    try:
        root.geometry("1200x800+100+100")
        instance = appmod.HivePlannerApp(root)
        root.update()
        yield instance, appmod, cfg_dir, (saved_a.resolve(), saved_b.resolve(), new_one.resolve())
    finally:
        for child in list(root.winfo_children()):
            if isinstance(child, tk.Toplevel):
                child.destroy()
        theme.set_touch_mode(root, False)
        root.destroy()


def _buttons(panel) -> list[str]:
    return [w.cget("text") for row in panel.controls_card.winfo_children() for w in row.winfo_children()
            if isinstance(w, ttk.Button)]


def _on_disk(cfg_dir: Path) -> list[str]:
    return json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))["pager_folders"]


def test_saved_pager_blocks_come_up_folded_beside_the_first_open_one(launcher) -> None:
    app, _appmod, _cfg, (saved_a, saved_b, _new) = launcher
    panels = app._pager_extra_panels()
    assert list(panels) == [str(saved_a), str(saved_b)]
    for panel in panels.values():
        assert panel.collapsed.get() is True and panel._body.winfo_manager() == ""
        assert "✕" in _buttons(panel) and "+" not in _buttons(panel)
    first = app._pager_panel_for()
    assert first.collapsed.get() is False and first._body.winfo_manager() == "pack"
    assert "+" in _buttons(first) and "✕" not in _buttons(first)


def test_plus_and_cross_keep_the_saved_config_in_step(launcher, monkeypatch) -> None:
    app, appmod, cfg_dir, (saved_a, saved_b, new_one) = launcher
    monkeypatch.setattr(appmod.filedialog, "askdirectory", lambda **k: str(new_one))
    app._on_add_pager()
    assert _on_disk(cfg_dir) == [str(saved_a), str(saved_b), str(new_one)]
    app._on_remove_pager(str(saved_a))
    assert _on_disk(cfg_dir) == [str(saved_b), str(new_one)]
    assert list(app._pager_extra_panels()) == [str(saved_b), str(new_one)]


def test_the_first_block_still_follows_the_active_project(launcher) -> None:
    app, _appmod, _cfg, _folders = launcher
    assert app._pager_panel_for().root_of() == app._pager_root()
    assert all(p.root_of() != app._pager_root() for p in app._pager_extra_panels().values())


def test_messages_for_a_gone_folder_warns_and_opens_nothing(launcher, monkeypatch) -> None:
    import shutil

    from hive_planner.launcher import messages_window

    app, appmod, _cfg, (saved_a, _saved_b, _new) = launcher
    opened: list = []
    warned: list = []
    monkeypatch.setattr(messages_window, "open_messages", lambda *a, **k: opened.append(a))
    monkeypatch.setattr(appmod.messagebox, "showwarning", lambda title, text, **k: warned.append(text))
    shutil.rmtree(saved_a)  # the folder is gone while the block stays on the page
    app._pager_extra_panels()[str(saved_a)].on_messages()
    assert opened == [] and "This folder is gone" in warned[-1]


def _pump(root, seconds: float) -> None:
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.01)


def _short_of_top(app) -> int:
    """How far below the top of the Controls view the pager card sits, in pixels."""
    return app._pager_card.winfo_rooty() - app._controls_canvas.winfo_rooty()


def test_the_first_press_of_pager_lands_on_the_card(launcher, monkeypatch) -> None:
    """R110: pressed before the Controls tab was ever shown, so before it was measured."""
    app, appmod, _cfg, _folders = launcher
    active = app._active_linked_root()
    monkeypatch.setattr(appmod.HivePlannerApp, "_codespec_project_root", lambda _self: active)
    app._controls_deck.sync()  # the loop blocks, above the pager card
    app._on_open_pager()
    _pump(app.root, 2.0)
    assert app._pager_card.winfo_y() > app._controls_canvas.winfo_height()  # there was something to scroll past
    assert abs(_short_of_top(app)) <= 2


def test_scrolling_away_after_the_jump_is_left_alone(launcher, monkeypatch) -> None:
    app, appmod, _cfg, _folders = launcher
    active = app._active_linked_root()
    monkeypatch.setattr(appmod.HivePlannerApp, "_codespec_project_root", lambda _self: active)
    app._controls_deck.sync()
    app._on_open_pager()
    _pump(app.root, 0.5)
    app._controls_canvas.yview_moveto(0)  # the person scrolls back up
    _pump(app.root, 1.5)
    assert app._controls_canvas.yview()[0] == 0.0
