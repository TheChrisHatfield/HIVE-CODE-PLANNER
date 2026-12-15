"""R139: cartridges that come with Hive."""

from __future__ import annotations

from pathlib import Path

import pytest

from hive_planner import pager, pager_presets

NAME = "agentic-cluster-playbook"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / pager.CONFIG_NAME).write_text("[slots.lead]\n", encoding="utf-8")
    return tmp_path


def test_a_new_repo_lists_and_preselects_the_playbook_without_writing_anything(root) -> None:
    before = sorted(root.rglob("*"))
    assert pager_presets.names(root) == [NAME] and pager_presets.selected(root) == NAME
    assert pager_presets.read(root, NAME).startswith("# Agentic cluster playbook")
    assert sorted(root.rglob("*")) == before


def test_sending_it_gives_the_agent_a_file_inside_the_project(root) -> None:
    pager.ensure_store(root)
    assert pager_presets.send(root, NAME, "lead")["sent_to"] == ["lead"]
    body = pager.read_open(root, "lead")[0]["body"]
    path = Path(body.rsplit("before going on: ", 1)[1])
    assert path.is_relative_to(root.resolve()) and path.read_text(encoding="utf-8") == pager_presets.read(root, NAME)
    assert pager_presets.active_for(root, "lead").startswith("# Agentic cluster playbook")


def test_your_own_file_of_that_name_is_used_until_you_remove_it(root) -> None:
    mine = root / f"{NAME}.md"
    mine.write_text("my rules\n", encoding="utf-8")
    pager_presets.add(root, mine, replace=True)
    assert pager_presets.read(root, NAME) == "my rules\n" and pager_presets.names(root) == [NAME]
    pager_presets.remove(root, NAME)
    assert pager_presets.read(root, NAME).startswith("# Agentic cluster playbook")


def test_ejecting_it_saves_a_copy_and_it_stays_listed(root, tmp_path_factory) -> None:
    out = tmp_path_factory.mktemp("out")
    pager_presets.eject(root, NAME, out)
    assert (out / f"{NAME}.md").read_text(encoding="utf-8") == pager_presets.read(root, NAME)
    assert pager_presets.names(root) == [NAME]


def test_a_repo_cartridge_is_picked_before_the_built_in_one(root) -> None:
    (root / "zz.md").write_text("z\n", encoding="utf-8")
    pager_presets.add(root, root / "zz.md")
    assert pager_presets.names(root) == [NAME, "zz"] and pager_presets.selected(root) == "zz"


def test_a_copy_that_already_matches_is_not_rewritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = pager_presets.read(tmp_path, NAME).strip()
    pager_presets._page_body(tmp_path, NAME, text, 100)  # makes the copy inside the project
    monkeypatch.setattr(pager, "_write_small", lambda *a, **k: pytest.fail("an agent may be reading it"))
    pager_presets._page_body(tmp_path, NAME, text, 100)
