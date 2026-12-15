"""R139: the launcher's load, eject and send buttons for preset cartridges."""

from __future__ import annotations

from pathlib import Path

import pytest

from hive_planner import pager, pager_presets
from hive_planner.launcher import pager_panel


@pytest.fixture(autouse=True)
def _no_built_in_cartridges(tmp_path_factory, monkeypatch):
    """These are about a repo's own cartridges; the ones that come with Hive have their own tests."""
    monkeypatch.setattr(pager_presets, "TEMPLATES", tmp_path_factory.mktemp("no-templates"))


@pytest.fixture
def panel(tmp_path: Path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    app.withdraw()
    root = tmp_path / "repo"
    root.mkdir()
    (root / pager.CONFIG_NAME).write_text("[slots.lead]\n", encoding="utf-8")
    said: list[str] = []
    answers = {"yes": True, "open": "", "save": ""}
    for kind in ("showwarning", "showinfo"):
        monkeypatch.setattr(pager_panel.messagebox, kind, lambda title, text: said.append(text))
    monkeypatch.setattr(pager_panel.messagebox, "askyesno", lambda *a, **k: answers["yes"])
    monkeypatch.setattr(pager_panel.filedialog, "askopenfilename", lambda **k: answers["open"])
    monkeypatch.setattr(pager_panel.filedialog, "asksaveasfilename", lambda **k: answers["save"])
    it = pager_panel.PagerPanel(lambda: root)
    it.snap = {"root": str(root)}
    monkeypatch.setattr(it, "refresh", lambda force=False: None)
    yield it, root, said, answers
    app.destroy()


def _md(tmp_path: Path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_load_remembers_the_cartridge_and_a_new_name_adds_another(panel, tmp_path):
    it, root, said, answers = panel
    answers["open"] = _md(tmp_path, "flow.md", "one")
    it.on_load_preset()
    it.preset_name.set("second-flow")
    it.on_load_preset()
    assert pager_presets.names(root) == ["flow", "second-flow"] and pager_presets.selected(root) == "second-flow"
    assert said == []


def test_load_asks_before_replacing(panel, tmp_path):
    it, root, _, answers = panel
    answers["open"] = _md(tmp_path, "flow.md", "one")
    it.on_load_preset()
    answers["open"], answers["yes"] = _md(tmp_path, "flow.md", "two"), False
    it.on_load_preset()
    assert pager_presets.read(root, "flow") == "one\n"
    answers["yes"] = True
    it.on_load_preset()
    assert pager_presets.read(root, "flow") == "two\n"


def test_eject_saves_a_copy_and_cancel_keeps_it(panel, tmp_path):
    it, root, said, answers = panel
    answers["open"] = _md(tmp_path, "flow.md", "one")
    it.on_load_preset()
    it.preset_pick.set("flow")
    it.on_eject_preset()  # the save dialog was cancelled
    assert pager_presets.names(root) == ["flow"]
    answers["save"] = str(tmp_path / "carried.md")
    it.on_eject_preset()
    assert pager_presets.names(root) == [] and Path(answers["save"]).read_text(encoding="utf-8") == "one\n"
    assert said == []


def test_a_failed_eject_takes_nothing_out(panel, tmp_path):
    it, root, said, answers = panel
    answers["open"] = _md(tmp_path, "flow.md", "one")
    it.on_load_preset()
    it.preset_pick.set("flow")
    answers["save"] = str(tmp_path / "no-such-folder" / "flow.md")
    it.on_eject_preset()
    assert pager_presets.names(root) == ["flow"] and "cannot save" in said[0]


def test_send_reports_who_got_it(panel, tmp_path):
    it, root, said, answers = panel
    answers["open"] = _md(tmp_path, "flow.md", "one")
    it.on_load_preset()
    it.preset_pick.set("flow")
    it.preset_target.set("lead")
    it.on_send_preset()
    assert said == ["Sent 'flow' to lead."] and pager_presets.loaded(root) == {"lead": "flow"}


def test_the_card_lists_the_cartridges_and_who_holds_them(panel, tmp_path):
    it, root, _, _ = panel
    pager_presets.add(root, _md(tmp_path, "flow.md", "one"))
    pager_presets.send(root, "flow", "lead")
    snap = pager_panel.snapshot(root)
    assert snap["presets"] == {"names": ["flow"], "loaded": {"lead": "flow"}, "selected": "flow"}
    it._load_presets(snap)
    assert it.preset_pick.get() == "flow" and it.preset_target.get() == "lead" and "lead: flow" in it.preset_note.get()


def test_a_name_typed_in_plain_words_is_accepted(panel, tmp_path):
    it, root, said, answers = panel
    answers["open"] = _md(tmp_path, "flow.md", "one")
    it.preset_name.set("My Review Flow")
    it.on_load_preset()
    assert pager_presets.names(root) == ["my-review-flow"] and said == []


def test_a_file_no_command_could_use_is_not_listed(panel, tmp_path):
    it, root, _, answers = panel
    answers["open"] = _md(tmp_path, "flow.md", "one")
    it.on_load_preset()
    pager_presets.path_of(root, "flow").with_name("My Notes.md").write_text("by hand", encoding="utf-8")
    assert pager_presets.names(root) == ["flow"]


def test_ejecting_a_built_in_says_it_stays(panel, monkeypatch) -> None:
    it, root, said, answers = panel

    shipped = root.parent / "shipped"
    shipped.mkdir()
    (shipped / "house.md").write_text("house rules\n", encoding="utf-8")
    monkeypatch.setattr(pager_presets, "TEMPLATES", shipped)
    it.preset_pick.set("house")
    answers["save"] = str(root.parent / "carried.md")
    it.on_eject_preset()
    assert pager_presets.names(root) == ["house"] and "comes with Hive" in said[-1]
