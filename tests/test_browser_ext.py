"""Tests for the bundled browser extension: packaging, install, detection, set-up, CLI, home button."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from hive_planner import browser_ext
from hive_planner.browser_ext import (
    BROWSERS,
    BrowserExtError,
    bundled_extension_dir,
    detect_browsers,
    install_extension,
    pack_extension_as_crx,
    package_extension,
    read_manifest,
    set_up_for_browser,
)
from hive_planner.cli import main
from hive_planner.launcher.home_groups import HOME_ACTIONS, default_home_groups, normalize_home_groups


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """No real registry, PATH, browsers, or Explorer windows; LOCALAPPDATA is a temp folder."""
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    monkeypatch.setattr(browser_ext, "_registry_exe", lambda _name: None)
    monkeypatch.setattr(browser_ext.shutil, "which", lambda _name: None)
    monkeypatch.setattr(browser_ext.os, "startfile", lambda _p: None, raising=False)
    return local


# --- bundle, packaging, install ---------------------------------------------

def test_bundled_manifest_is_mv3_hive_chat_capture():
    manifest = read_manifest()
    assert manifest["manifest_version"] == 3
    assert manifest["name"] == "Hive Chat Capture"
    assert (bundled_extension_dir() / "content" / "content.js").is_file()


def test_package_puts_manifest_at_zip_root(tmp_path):
    out = package_extension(tmp_path / "ext.zip")
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
    assert "manifest.json" in names and "content/api.js" in names
    assert not any(name.endswith(".zip") for name in names)


def test_package_refuses_output_inside_bundle():
    inside = bundled_extension_dir() / "out.zip"
    with pytest.raises(BrowserExtError, match="outside the extension folder"):
        package_extension(inside)
    assert not inside.exists()


def test_install_copies_and_replaces_own_copy(tmp_path):
    target = tmp_path / "ext"
    install_extension(target)
    (target / "stale.txt").write_text("old", encoding="utf-8")
    install_extension(target)
    assert not (target / "stale.txt").exists()
    assert (target / "manifest.json").is_file()
    assert not (tmp_path / "ext.installing").exists()


def test_install_refuses_unrelated_folder(tmp_path):
    target = tmp_path / "other"
    target.mkdir()
    (target / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(BrowserExtError, match="not a readable copy"):
        install_extension(target)
    assert (target / "keep.txt").exists()


def test_install_refuses_corrupt_copy_with_clear_message(tmp_path):
    target = tmp_path / "ext"
    install_extension(target)
    (target / "manifest.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(BrowserExtError, match="Delete that folder by hand"):
        install_extension(target)


def test_install_refuses_target_inside_bundle():
    with pytest.raises(BrowserExtError, match="overlap"):
        install_extension(bundled_extension_dir() / "nested")


def test_failed_copy_keeps_working_copy(tmp_path, monkeypatch):
    target = tmp_path / "ext"
    install_extension(target)
    (target / "marker.txt").write_text("keep me", encoding="utf-8")

    def locked(*_a, **_kw):
        raise PermissionError("locked by another program")

    monkeypatch.setattr(browser_ext.shutil, "copytree", locked)
    with pytest.raises(BrowserExtError, match="Could not install"):
        install_extension(target)
    assert (target / "marker.txt").read_text(encoding="utf-8") == "keep me"
    assert not (tmp_path / "ext.installing").exists()


# --- detection and set-up -----------------------------------------------------

def test_detects_chrome_from_program_files(tmp_path):
    exe = tmp_path / "pf" / "Google" / "Chrome" / "Application" / "chrome.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    assert detect_browsers()["chrome"] == exe
    assert detect_browsers()["edge"] is None


def test_detects_opera_from_local_appdata(isolated_env):
    exe = isolated_env / "Programs" / "Opera" / "launcher.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    assert detect_browsers()["opera"] == exe


def test_opera_generic_name_not_matched_on_path(tmp_path, monkeypatch):
    rogue = tmp_path / "launcher.exe"
    rogue.write_text("", encoding="utf-8")
    monkeypatch.setattr(browser_ext.shutil, "which", lambda _name: str(rogue))
    assert detect_browsers()["opera"] is None


def test_firefox_is_unsupported():
    assert BROWSERS["firefox"].page is None
    with pytest.raises(BrowserExtError, match="not supported yet"):
        set_up_for_browser("firefox", detected={})


def test_unknown_and_missing_browsers_are_rejected():
    with pytest.raises(BrowserExtError, match="Unknown browser"):
        set_up_for_browser("netscape", detected={})
    with pytest.raises(BrowserExtError, match="not found"):
        set_up_for_browser("chrome", detected={"chrome": None})


def test_set_up_opens_extensions_page_and_returns_steps(tmp_path, monkeypatch):
    exe = tmp_path / "chrome.exe"
    exe.write_text("", encoding="utf-8")
    launched: list[list[str]] = []
    monkeypatch.setattr(browser_ext.subprocess, "Popen", lambda args, **_kw: launched.append(args))

    opened: list[str] = []
    monkeypatch.setattr(browser_ext.os, "startfile", lambda path: opened.append(str(path)), raising=False)

    folder, guide = set_up_for_browser("chrome", detected={"chrome": exe})

    assert launched == [[str(exe), "chrome://extensions"]]
    assert "chrome://extensions" in guide.steps[0]  # browsers ignore it on the command line, so the user enters it
    assert (folder / "manifest.json").is_file()
    assert any("Load unpacked" in step for step in guide.steps)
    assert any("Reload" in note for note in guide.notes)
    assert "Google Chrome is starting" in guide.done
    assert opened == []  # no File Explorer window: it would cover the browser the user needs next


def test_install_guide_numbers_the_steps_and_not_the_notes():
    guide = browser_ext.InstallGuide(done="Done.", steps=("First.", "Second."), notes=("Mind this.",))
    assert guide.lines() == ["Done.", "1. First.", "2. Second.", "Mind this."]


def test_set_up_reports_browser_start_failure(tmp_path, monkeypatch):
    exe = tmp_path / "chrome.exe"
    exe.write_text("", encoding="utf-8")

    def cannot_start(*_a, **_kw):
        raise OSError("access denied")

    monkeypatch.setattr(browser_ext.subprocess, "Popen", cannot_start)
    with pytest.raises(BrowserExtError, match="Could not start Google Chrome"):
        set_up_for_browser("chrome", detected={"chrome": exe})


# --- CLI ----------------------------------------------------------------------

def test_cli_path_install_package(tmp_path, capsys):
    assert main(["browser-ext", "path"]) == 0
    assert "hive-chat-capture" in capsys.readouterr().out
    assert main(["browser-ext", "install", "--to", str(tmp_path / "loaded")]) == 0
    assert (tmp_path / "loaded" / "manifest.json").is_file()
    assert main(["browser-ext", "package", "--out", str(tmp_path / "ext.zip")]) == 0
    assert (tmp_path / "ext.zip").is_file()


def test_cli_removed_pages_command_is_gone():
    with pytest.raises(SystemExit):
        main(["browser-ext", "pages"])


def test_cli_pack_crx(tmp_path, monkeypatch, capsys):
    paired: list = []
    monkeypatch.setattr(browser_ext.subprocess, "run", lambda args, **kw: _fake_pack_run(paired, args, **kw))
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_text("x")
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: {"chrome": fake_exe})
    assert main(["browser-ext", "pack-crx", "--to", str(tmp_path / "downloads")]) == 0
    out = capsys.readouterr().out
    assert "hive-chat-capture-v" in out
    assert "3. Drag the file onto the page" in out
    assert (tmp_path / "downloads" / f"hive-chat-capture-v{read_manifest()['version']}.crx").is_file()


# --- home button ----------------------------------------------------------------

def test_button_has_label_and_tooltip():
    spec = HOME_ACTIONS["install_browser_ext"]
    assert spec["label"] and spec["tooltip"]


def test_default_layout_places_button_after_features_in_project():
    project = next(g for g in default_home_groups() if g["id"] == "project")
    assert project["actions"].index("install_browser_ext") == project["actions"].index("features") + 1


def test_saved_layout_without_button_gets_it_after_features():
    saved = [
        {"id": "project", "title": "Project", "actions": ["ci_check", "features", "explore"]},
        {"id": "setup", "title": "Setup", "actions": ["verify_pins"]},
    ]
    project = normalize_home_groups(saved)[0]
    assert project["actions"] == ["ci_check", "features", "install_browser_ext", "explore"]


def test_registry_value_must_name_the_expected_exe(tmp_path):
    real = tmp_path / "chrome.exe"
    real.write_text("", encoding="utf-8")
    evil = tmp_path / "evil.exe"
    evil.write_text("", encoding="utf-8")
    assert browser_ext._checked_registered_path("chrome.exe", str(real)) == real
    assert browser_ext._checked_registered_path("chrome.exe", str(evil)) is None
    assert browser_ext._checked_registered_path("chrome.exe", str(tmp_path / "missing" / "chrome.exe")) is None
    assert browser_ext._checked_registered_path("chrome.exe", None) is None


def test_a_failed_install_keeps_the_working_copy(tmp_path, monkeypatch):
    """If the new copy cannot be moved into place, the old working copy is put back, not lost."""
    from pathlib import Path as _Path

    target = tmp_path / "ext"
    install_extension(target)
    (target / "keep.txt").write_text("working", encoding="utf-8")
    real_rename = _Path.rename

    def refuse_the_new_copy(self, new):
        if self.name.endswith(".installing"):
            raise OSError("folder in use")
        return real_rename(self, new)

    monkeypatch.setattr(_Path, "rename", refuse_the_new_copy)
    with pytest.raises(BrowserExtError, match="Could not install"):
        install_extension(target)
    monkeypatch.undo()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "working"
    assert (target / "manifest.json").is_file()
    assert not (tmp_path / "ext.previous").exists()


def test_a_locked_old_copy_is_left_alone(tmp_path, monkeypatch):
    """If the old copy cannot be moved aside (Windows: folder in use), nothing else is touched."""
    from pathlib import Path as _Path

    target = tmp_path / "ext"
    install_extension(target)
    (target / "keep.txt").write_text("working", encoding="utf-8")
    real_rename = _Path.rename

    def refuse_the_old_copy(self, new):
        if self.name == "ext":
            raise OSError("folder in use")
        return real_rename(self, new)

    monkeypatch.setattr(_Path, "rename", refuse_the_old_copy)
    with pytest.raises(BrowserExtError, match="Could not install"):
        install_extension(target)
    monkeypatch.undo()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "working"
    assert not (tmp_path / "ext.installing").exists()


def test_a_failed_restore_says_where_the_working_copy_is(tmp_path, monkeypatch):
    """If the new copy and the restore both fail, the message names the folder holding the old copy."""
    from pathlib import Path as _Path

    target = tmp_path / "ext"
    install_extension(target)
    real_rename = _Path.rename

    def refuse_both_moves(self, new):
        if self.name.endswith(".installing") or self.name.endswith(".previous"):
            raise OSError("folder in use")
        return real_rename(self, new)

    monkeypatch.setattr(_Path, "rename", refuse_both_moves)
    with pytest.raises(BrowserExtError, match=r"kept at .*\.previous"):
        install_extension(target)
    monkeypatch.undo()
    assert (tmp_path / "ext.previous" / "manifest.json").is_file()


def test_set_up_names_the_version_it_copied(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_ext.subprocess, "Popen", lambda *_a, **_k: None)
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_text("x")
    folder, guide = set_up_for_browser("chrome", {"chrome": fake_exe})
    assert f"v{read_manifest()['version']}" in guide.done
    assert read_manifest(folder)["version"] == read_manifest()["version"]


# --- pack as .crx, to drag onto a browser's own extensions page -------------
#
# These stand in for a real Chromium browser's --pack-extension (a one-shot, no-UI build
# action; verified once by hand against real Chrome, see docs/specs/browser-extension/
# tasks.md B26), so the suite does not need a browser installed.


def _fake_pack_run(paired_before_pack, args, **_kw):
    import types

    source = key = None
    for a in args:
        if a.startswith("--pack-extension="):
            source = Path(a.split("=", 1)[1])
        if a.startswith("--pack-extension-key="):
            key = Path(a.split("=", 1)[1])
    assert source is not None
    paired_before_pack.append((source / "hive-config.json").is_file())
    key_bytes = key.read_bytes() if key and key.is_file() else b"freshly-generated-key"
    source.with_suffix(".crx").write_bytes(b"Cr24" + key_bytes[:8])
    if key is None:
        source.with_suffix(".pem").write_bytes(b"freshly-generated-key")
    return types.SimpleNamespace(returncode=0, stdout="", stderr="")


def test_pack_extension_as_crx_writes_a_versioned_file(tmp_path, monkeypatch):
    paired = []
    monkeypatch.setattr(browser_ext.subprocess, "run", lambda args, **kw: _fake_pack_run(paired, args, **kw))
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_text("x")
    dest = tmp_path / "downloads"
    crx, guide = pack_extension_as_crx(dest, detected={"chrome": fake_exe})
    assert crx == dest / f"hive-chat-capture-v{read_manifest()['version']}.crx"
    assert crx.is_file()
    assert paired == [True]  # paired with this Hive before the browser packed it
    assert crx.name in guide.done and str(dest) in guide.done
    assert any("Drag the file" in step for step in guide.steps)
    assert any("not listed in the Chrome Web Store" in note for note in guide.notes)  # said before the user meets it


def test_pack_extension_as_crx_reuses_the_signing_key_so_the_id_stays_stable(tmp_path, monkeypatch):
    paired = []
    monkeypatch.setattr(browser_ext.subprocess, "run", lambda args, **kw: _fake_pack_run(paired, args, **kw))
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_text("x")
    dest = tmp_path / "downloads"
    crx1, _ = pack_extension_as_crx(dest, detected={"chrome": fake_exe})
    first_bytes = crx1.read_bytes()
    crx2, _ = pack_extension_as_crx(dest, detected={"chrome": fake_exe})
    assert crx2.read_bytes() == first_bytes  # the second pack reused the first's key


def test_pack_extension_as_crx_prefers_whichever_chromium_browser_is_found(tmp_path, monkeypatch):
    used = []

    def fake_run(args, **kw):
        used.append(args[0])
        return _fake_pack_run([], args, **kw)

    monkeypatch.setattr(browser_ext.subprocess, "run", fake_run)
    edge_exe = tmp_path / "msedge.exe"
    edge_exe.write_text("x")
    pack_extension_as_crx(tmp_path / "downloads", detected={"chrome": None, "edge": edge_exe})
    assert used == [str(edge_exe)]


def test_pack_extension_as_crx_without_any_browser_refuses(tmp_path):
    with pytest.raises(BrowserExtError, match="No installed Chromium browser"):
        pack_extension_as_crx(tmp_path / "downloads", detected=dict.fromkeys(browser_ext.BROWSERS))


def test_pack_extension_as_crx_reports_a_packer_failure(tmp_path, monkeypatch):
    import types

    monkeypatch.setattr(
        browser_ext.subprocess, "run", lambda *_a, **_k: types.SimpleNamespace(returncode=1, stdout="", stderr="boom")
    )
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_text("x")
    with pytest.raises(BrowserExtError, match="boom"):
        pack_extension_as_crx(tmp_path / "downloads", detected={"chrome": fake_exe})


def test_pack_extension_as_crx_reports_a_launch_failure(tmp_path, monkeypatch):
    def refuse(*_a, **_k):
        raise OSError("access denied")

    monkeypatch.setattr(browser_ext.subprocess, "run", refuse)
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_text("x")
    with pytest.raises(BrowserExtError, match="Could not run the browser's packer"):
        pack_extension_as_crx(tmp_path / "downloads", detected={"chrome": fake_exe})
