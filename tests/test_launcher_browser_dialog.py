"""The browser-extension dialog: readable text, a short procedure, and what each button leaves behind."""

from __future__ import annotations

import tkinter as tk

import pytest


@pytest.fixture
def app(tmp_path, monkeypatch):
    from hive_planner.launcher import app as appmod

    cfg_dir = tmp_path / "cfg"
    monkeypatch.setattr("hive_planner.launcher.config.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.runtime_paths.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.launcher.agent_control.start_agent_control", lambda _a: None)
    monkeypatch.setattr(
        "hive_planner.launcher.voice_panel_controller.VoicePanelController.prestart_moshi",
        lambda _s: None,
    )
    from hive_planner.portable_runtime import clear_stale_tk_library_env

    clear_stale_tk_library_env()
    root = tk.Tk()
    try:
        root.geometry("1200x800+100+100")
        instance = appmod.HivePlannerApp(root)
        root.update()
        yield instance, root
    finally:
        for child in list(root.winfo_children()):
            if isinstance(child, tk.Toplevel):
                child.destroy()
        from hive_planner.launcher import theme

        theme.set_touch_mode(root, False)
        root.destroy()


def _labels(widget, out):
    """Every text on show: label and button texts, and each shown block of reading text."""
    from hive_planner.launcher.prose import Prose

    for child in widget.winfo_children():
        if isinstance(child, Prose):
            if child.winfo_manager():  # a block taken off the window is not on show
                out.append(child.plain_text())
            continue
        try:
            text = str(child.cget("text"))
            if text:
                out.append(text)
        except tk.TclError:
            pass
        _labels(child, out)
    return out


def _buttons(widget):
    from tkinter import ttk

    for child in widget.winfo_children():
        if isinstance(child, ttk.Button):
            yield child
        yield from _buttons(child)


def _click(dialog, text: str) -> None:
    next(b for b in _buttons(dialog) if str(b.cget("text")) == text and b.winfo_manager()).invoke()
    dialog.update()


def _open(instance, root, monkeypatch, *, browsers=("chrome",)):
    """Open the dialog with these browsers found. Returns (dialog, texts copied to the clipboard)."""
    from pathlib import Path

    from hive_planner import browser_ext

    detected = {k: None for k in browser_ext.BROWSERS}
    for key in browsers:
        detected[key] = Path(f"C:/fake/{key}.exe")
    copied: list[str] = []
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: detected)
    monkeypatch.setattr(instance.root, "clipboard_clear", copied.clear)
    monkeypatch.setattr(instance.root, "clipboard_append", copied.append)
    instance._on_install_browser_extension()
    root.update()
    dialog = [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)][-1]
    return dialog, copied


def test_no_browser_found_says_so(app, monkeypatch) -> None:
    from hive_planner import browser_ext

    instance, root = app
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: {k: None for k in browser_ext.BROWSERS})
    instance._on_install_browser_extension()
    root.update()
    dialogs = [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)]
    assert dialogs
    dialog = dialogs[-1]
    texts = _labels(dialog, [])
    assert any("No supported browser was found" in t for t in texts)
    dialog.update()
    assert dialog.winfo_width() >= dialog.winfo_reqwidth()
    assert dialog.winfo_height() >= dialog.winfo_reqheight()


def test_a_found_browser_gets_no_hint(app, monkeypatch) -> None:
    from pathlib import Path

    from hive_planner import browser_ext

    instance, root = app
    detected = {k: None for k in browser_ext.BROWSERS}
    detected["chrome"] = Path("C:/fake/chrome.exe")
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: detected)
    instance._on_install_browser_extension()
    root.update()
    dialogs = [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)]
    texts = _labels(dialogs[-1], [])
    assert not any("No supported browser was found" in t for t in texts)


def test_the_dialog_grows_to_show_the_steps_after_install(app, monkeypatch) -> None:
    from pathlib import Path
    from tkinter import ttk

    from hive_planner import browser_ext

    instance, root = app
    detected = {k: None for k in browser_ext.BROWSERS}
    detected["chrome"] = Path("C:/fake/chrome.exe")
    folder = Path("C:/fake/HivePlanner/browser-extension/hive-chat-capture")
    steps = browser_ext.InstallGuide(
        done="Done.",
        steps=tuple(f"Step {n}: a long instruction about what to do next in the browser window." for n in range(5)),
        notes=("A long note about something to keep in mind while the capture runs.",) * 3,
    )
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: detected)
    monkeypatch.setattr(browser_ext, "set_up_for_browser", lambda key, found=None: (folder, steps))
    monkeypatch.setattr(instance.root, "clipboard_clear", lambda: None)
    monkeypatch.setattr(instance.root, "clipboard_append", lambda _s: None)
    instance._on_install_browser_extension()
    root.update()
    dialog = [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)][-1]

    def buttons(widget):
        for child in widget.winfo_children():
            if isinstance(child, ttk.Button):
                yield child
            yield from buttons(child)

    next(b for b in buttons(dialog) if str(b.cget("text")) == "Install").invoke()
    dialog.update()
    assert dialog.winfo_height() >= dialog.winfo_reqheight()
    assert dialog.winfo_height() <= dialog.winfo_screenheight()


def test_download_as_a_file_asks_for_a_folder_and_shows_the_crx_steps(app, monkeypatch) -> None:
    from pathlib import Path
    from tkinter import ttk

    from hive_planner import browser_ext

    instance, root = app
    detected = {k: None for k in browser_ext.BROWSERS}
    detected["chrome"] = Path("C:/fake/chrome.exe")
    crx = Path("C:/fake/Downloads/hive-chat-capture-v2.1.0.crx")
    steps = browser_ext.InstallGuide(
        done="Saved hive-chat-capture-v2.1.0.crx in C:/fake/Downloads.",
        steps=("Open the extensions page.", "Drag that file onto the page."),
        notes=("Keep Hive open.",),
    )
    asked: list[str] = []
    packed: list[tuple] = []
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: detected)
    monkeypatch.setattr(
        "hive_planner.launcher.app.filedialog.askdirectory",
        lambda **kw: asked.append(kw) or "C:/fake/Downloads",
    )
    monkeypatch.setattr(
        browser_ext,
        "pack_extension_as_crx",
        lambda folder, detected=None: (packed.append((folder, detected)), (crx, steps))[1],
    )
    monkeypatch.setattr(instance.root, "clipboard_clear", lambda: None)
    monkeypatch.setattr(instance.root, "clipboard_append", lambda _s: None)
    instance._on_install_browser_extension()
    root.update()
    dialog = [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)][-1]

    def buttons(widget):
        for child in widget.winfo_children():
            if isinstance(child, ttk.Button):
                yield child
            yield from buttons(child)

    next(b for b in buttons(dialog) if str(b.cget("text")) == "Download as a file").invoke()
    dialog.update()
    assert asked
    assert packed and packed[0][0] == Path("C:/fake/Downloads")
    texts = _labels(dialog, [])
    assert any("2. Drag that file onto the page." in t for t in texts)
    # The file is found by its folder; there is no address to copy on this path.
    shown = [str(b.cget("text")) for b in buttons(dialog) if b.winfo_manager()]
    assert "Copy folder path" in shown and "Copy address" not in shown


def test_download_as_a_file_does_nothing_if_the_folder_pick_is_cancelled(app, monkeypatch) -> None:
    from pathlib import Path
    from tkinter import ttk

    from hive_planner import browser_ext

    instance, root = app
    detected = {k: None for k in browser_ext.BROWSERS}
    detected["chrome"] = Path("C:/fake/chrome.exe")
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: detected)
    monkeypatch.setattr("hive_planner.launcher.app.filedialog.askdirectory", lambda **_kw: "")
    called = []
    monkeypatch.setattr(browser_ext, "pack_extension_as_crx", lambda *a, **k: called.append(1))
    instance._on_install_browser_extension()
    root.update()
    dialog = [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)][-1]

    def buttons(widget):
        for child in widget.winfo_children():
            if isinstance(child, ttk.Button):
                yield child
            yield from buttons(child)

    next(b for b in buttons(dialog) if str(b.cget("text")) == "Download as a file").invoke()
    assert called == []


def test_a_folder_that_cannot_be_written_is_said(app, monkeypatch) -> None:
    from pathlib import Path
    from tkinter import ttk

    from hive_planner import browser_ext

    instance, root = app
    detected = {k: None for k in browser_ext.BROWSERS}
    detected["chrome"] = Path("C:/fake/chrome.exe")
    shown: list[str] = []
    monkeypatch.setattr(browser_ext, "detect_browsers", lambda: detected)
    monkeypatch.setattr("hive_planner.launcher.app.filedialog.askdirectory", lambda **kw: "C:/fake/Protected")
    monkeypatch.setattr("hive_planner.launcher.app.messagebox.showerror", lambda title, text, **kw: shown.append(text))

    def denied(folder, detected=None):
        raise PermissionError("access is denied")

    monkeypatch.setattr(browser_ext, "pack_extension_as_crx", denied)
    instance._on_install_browser_extension()
    root.update()
    dialog = [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)][-1]

    def buttons(widget):
        for child in widget.winfo_children():
            if isinstance(child, ttk.Button):
                yield child
            yield from buttons(child)

    next(b for b in buttons(dialog) if str(b.cget("text")) == "Download as a file").invoke()
    assert shown == ["access is denied"]


def test_the_reading_text_is_large_and_has_room_between_lines(app, monkeypatch) -> None:
    from tkinter import font as tkfont

    from hive_planner.launcher.prose import Prose

    instance, root = app
    dialog, _copied = _open(instance, root, monkeypatch)

    def proses(widget):
        for child in widget.winfo_children():
            if isinstance(child, Prose):
                yield child
            yield from proses(child)

    found = list(proses(dialog))
    assert found
    for prose in found:
        text = prose._text
        assert tkfont.Font(font=text.cget("font")).actual("size") >= 11
        for style in ("body", "step", "note"):
            assert int(str(text.tag_cget(style, "spacing2"))) >= 4, style  # room between wrapped lines
            assert int(str(text.tag_cget(style, "spacing3"))) >= 6, style  # and more between paragraphs
        assert prose.winfo_height() >= prose.content_height() > 1  # nothing is cut off


def test_the_dialog_opens_with_a_short_numbered_procedure(app, monkeypatch) -> None:
    instance, root = app
    dialog, _copied = _open(instance, root, monkeypatch, browsers=("chrome", "edge"))
    page = "\n".join(_labels(dialog, []))
    assert "1. Click Install." in page and "2. In the browser" in page and "3. Click Load unpacked" in page
    assert "Google Chrome" in page and "Microsoft Edge" in page
    assert "Not found on this computer: Brave, Opera, Vivaldi. Not supported yet: Firefox." in page
    assert "not listed in the Chrome Web Store" in page  # the file route says what Chrome will show, before the click
    assert dialog.winfo_height() >= dialog.winfo_reqheight()
    assert float(dialog.attributes("-alpha")) == 1.0  # shown once it has its size


def test_install_puts_the_address_on_the_clipboard_and_offers_the_folder_path(app, monkeypatch) -> None:
    from pathlib import Path

    from hive_planner import browser_ext

    instance, root = app
    folder = Path("C:/fake/HivePlanner/browser-extension/hive-chat-capture")
    guide = browser_ext.InstallGuide(done="Copied.", steps=("Open the page.", "Load it."), notes=("Keep Hive open.",))
    monkeypatch.setattr(browser_ext, "set_up_for_browser", lambda key, found=None: (folder, guide))
    dialog, copied = _open(instance, root, monkeypatch)

    _click(dialog, "Install")

    assert copied == ["chrome://extensions"]  # needed first, so it is copied without a click
    page = "\n".join(_labels(dialog, []))
    assert "Finish in Google Chrome" in page
    assert "1. Open the page." in page and "2. Load it." in page
    assert str(folder) in page  # the path is shown, so it can also be read or selected
    assert "Keep Hive open." in page and "1. Keep Hive open." not in page  # a note is not a step
    assert "How to install" not in page  # the overview gave way to the real steps
    assert "The address is on your clipboard." in page

    _click(dialog, "Copy folder path")
    assert copied == [str(folder)]
    _click(dialog, "Copy address")
    assert copied == ["chrome://extensions"]
    assert dialog.winfo_height() >= dialog.winfo_reqheight()


def test_a_clipboard_that_refuses_is_said_and_the_steps_still_show(app, monkeypatch) -> None:
    from pathlib import Path

    from hive_planner import browser_ext

    instance, root = app
    guide = browser_ext.InstallGuide(done="Copied.", steps=("Open the page.",))
    monkeypatch.setattr(browser_ext, "set_up_for_browser", lambda key, found=None: (Path("C:/fake/ext"), guide))
    dialog, _copied = _open(instance, root, monkeypatch)

    def refuse() -> None:
        raise tk.TclError("clipboard is busy")

    monkeypatch.setattr(instance.root, "clipboard_clear", refuse)
    _click(dialog, "Install")
    page = "\n".join(_labels(dialog, []))
    assert "Could not copy." in page and "1. Open the page." in page


def test_a_browser_capture_is_reported_in_output_like_loaded_sources(app, tmp_path) -> None:
    instance, root = app
    emitted: list[str] = []
    kept: list[tuple[str, str]] = []
    instance._emit_home_log = emitted.append
    instance._remember_home_log_for_scope = lambda scope, line: kept.append((scope, line))
    saved = "context-library/sources/chats/claude/my-chat-1.md"

    instance._announce_chat_capture(None, tmp_path / "alpha", {"title": "My chat", "saved": saved, "ingested": True})
    root.update()
    assert emitted[0] == 'Sources loaded — chat "My chat" added to alpha from the browser extension, indexed.'
    assert emitted[1] == f"  staged: {saved}"
    assert kept == []  # the active project: one copy, not two

    emitted.clear()
    other = tmp_path / "beta"
    instance._announce_chat_capture(
        str(other), other, {"title": "T", "saved": saved, "ingested": False, "warnings": ["ingest failed"]}
    )
    assert "added to beta" in emitted[0] and "not indexed yet" in emitted[0]
    assert emitted[2] == "Warning: ingest failed"
    assert [line for _scope, line in kept] == emitted  # also in that project's own Output


def test_a_chat_title_cannot_forge_output_lines(app, tmp_path) -> None:
    instance, _root = app
    emitted: list[str] = []
    instance._emit_home_log = emitted.append
    title = "ok\nSources loaded - fake\r\n\x1b[31m\x00" + "z" * 300
    instance._announce_chat_capture(
        None, tmp_path, {"title": title, "saved": "s.md", "ingested": True, "warnings": ["boom\nsecond line"]}
    )
    assert len(emitted) == 3 and all(line.isprintable() for line in emitted)
    assert 'chat "ok Sources loaded - fake' in emitted[0] and "z" * 90 not in emitted[0]
    assert emitted[2] == "Warning: boom second line"
