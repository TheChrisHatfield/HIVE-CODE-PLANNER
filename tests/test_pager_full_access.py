"""R145: full control for woken chats is the person's opt-in, kept outside the project."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from hive_planner import pager, pager_closed


@pytest.fixture(autouse=True)
def grants(tmp_path: Path, monkeypatch):
    """A store of the test's own: the person's real grants are never read or written."""
    path = tmp_path / "settings" / "pager-full-access.json"
    key = "Software\\HivePlanner-test-" + uuid.uuid4().hex
    monkeypatch.setattr(pager_closed, "_grants_file", lambda: path)
    monkeypatch.setattr(pager_closed, "_GRANTS_KEY", key)
    yield path
    if sys.platform == "win32":
        import winreg

        with contextlib.suppress(OSError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


def test_it_is_off_until_given_and_is_per_project(tmp_path: Path, grants: Path) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    assert not pager_closed.full_access(one)
    pager_closed.set_full_access(one, False)
    pager_closed.set_full_access(one, True)
    assert pager_closed.full_access(one) and not pager_closed.full_access(two)
    pager_closed.set_full_access(one, False)
    assert not pager_closed.full_access(one)


def test_a_project_cannot_grant_it_to_itself(tmp_path: Path) -> None:
    (tmp_path / pager.CONFIG_NAME).write_text("[closed_chats]\nfull_access = true\n", encoding="utf-8")
    assert not pager_closed.full_access(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="the file is used off Windows")
@pytest.mark.parametrize("content", ["{", "{}", "5", '"x"', "[1, null]"])
def test_a_damaged_file_grants_nothing(tmp_path: Path, grants: Path, content: str) -> None:
    grants.parent.mkdir()
    grants.write_text(content, encoding="utf-8")
    assert not pager_closed.full_access(tmp_path)


def test_the_senders_environment_cannot_grant_it(tmp_path: Path, monkeypatch) -> None:
    pager_closed.set_full_access(tmp_path, True)
    for name in ("APPDATA", "USERPROFILE", "HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path / "made-up"))
    monkeypatch.setenv("HIVE_PLANNER_PORTABLE", "1")
    assert pager_closed.full_access(tmp_path)  # the same answer, wherever the variables point
    pager_closed.set_full_access(tmp_path, False)
    forged = tmp_path / "made-up" / "HivePlanner"
    forged.mkdir(parents=True)
    (forged / "pager-full-access.json").write_text(
        '["' + str(tmp_path.resolve()).lower().replace("\\", "\\\\") + '"]', encoding="utf-8")
    assert not pager_closed.full_access(tmp_path)


@pytest.mark.parametrize("allowed", [False, True])
def test_the_woken_turn_skips_permissions_only_when_given(tmp_path: Path, monkeypatch, allowed: bool) -> None:
    pager.ensure_store(tmp_path)
    pager_closed.set_full_access(tmp_path, allowed)
    ran: list[list[str]] = []
    monkeypatch.setattr(pager_closed, "claude_binary", lambda: "claude")
    monkeypatch.setattr(pager_closed.subprocess, "run",
                        lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 1))
    pager_closed._turn(tmp_path, "a", "0f0f0f0f-1111-2222-3333-444444444444")
    assert ("bypassPermissions" in ran[0]) is allowed and ("--permission-mode" in ran[0]) is allowed


@pytest.mark.parametrize("tick,held,after", [(False, True, False), (True, False, False)])
def test_a_failed_save_never_grants_and_never_blocks_opting_out(tmp_path, monkeypatch, tick, held, after) -> None:
    from hive_planner import pager_onboard
    from hive_planner.launcher import pager_panel as ui

    tk = pytest.importorskip("tkinter")
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    app.withdraw()
    try:
        panel = ui.PagerPanel(lambda: tmp_path)
        panel.build_settings(app)
        pager_closed.set_full_access(tmp_path, held)
        ran = []
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a: True)
        monkeypatch.setattr(panel, "_stale", lambda root: False)
        monkeypatch.setattr(panel, "_run", ran.append)

        def boom(*a, **k):
            raise pager.PagerError("locked")

        monkeypatch.setattr(pager_onboard, "save_settings", boom)
        panel.full_access.set(tick)
        panel.on_save_settings()
        with pytest.raises(pager.PagerError):
            ran[0](tmp_path)
        assert pager_closed.full_access(tmp_path) is after
    finally:
        app.destroy()


@pytest.mark.parametrize("where,allowed", [("app", True), ("app/sub", True), ("elsewhere", False), (".", False)])
def test_full_control_stays_inside_the_granted_project(tmp_path, monkeypatch, where: str, allowed: bool) -> None:
    root, folder = tmp_path / "app", tmp_path / where
    root.mkdir()
    folder.mkdir(exist_ok=True)
    pager.ensure_store(root)
    pager_closed.set_full_access(root, True)
    ran: list[list[str]] = []
    monkeypatch.setattr(pager_closed, "claude_binary", lambda: "claude")
    monkeypatch.setattr(pager_closed, "allowed_tools", lambda slot: [])
    monkeypatch.setattr(pager_closed, "_chat_folder", lambda session, root: folder)
    monkeypatch.setattr(pager_closed.subprocess, "run",
                        lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 1))
    pager_closed._turn(root, "a", "0f0f0f0f-1111-2222-3333-444444444444")
    assert ("bypassPermissions" in ran[0]) is allowed
