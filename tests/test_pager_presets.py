"""R139: preset cartridges, Markdown files that tell agents how to work, sent as the person."""

from __future__ import annotations

from pathlib import Path

import pytest

from hive_planner import pager, pager_onboard, pager_presets


@pytest.fixture(autouse=True)
def _no_built_in_cartridges(tmp_path_factory, monkeypatch):
    """These are about a repo's own cartridges; the ones that come with Hive have their own tests."""
    monkeypatch.setattr(pager_presets, "TEMPLATES", tmp_path_factory.mktemp("no-templates"))


@pytest.fixture(autouse=True)
def _no_chat_env(monkeypatch):
    for name in ("CLAUDE_CODE_SESSION_ID", "HIVE_PAGER_SESSION", "HIVE_PAGER_SLOT", "HIVE_PAGER_HEADLESS"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.fixture
def root(tmp_path) -> Path:
    (tmp_path / pager.CONFIG_NAME).write_text(
        "[slots.lead]\n[slots.builder]\n[clusters.crew]\nmembers = [\"lead\", \"builder\"]\nmode = \"all\"\n",
        encoding="utf-8")
    return tmp_path


def _file(root: Path, name: str, text: str | bytes) -> Path:
    path = root / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def _mail(root: Path, slot: str) -> list[dict]:
    return list(pager.latest_states(pager.read_slot(pager.slot_mailbox(root, slot))[0]).values())


def test_add_list_read_and_remove(root):
    name = pager_presets.add(root, _file(root, "My Review Flow.md", "# Rules\r\nReview twice.\r\n"))
    assert name == "my-review-flow" and pager_presets.names(root) == [name]
    assert pager_presets.read(root, name) == "# Rules\nReview twice.\n"
    pager_presets.remove(root, name)
    assert pager_presets.names(root) == []
    with pytest.raises(pager.PagerError):
        pager_presets.remove(root, name)


@pytest.mark.parametrize(("file", "content", "why"), [
    ("a.exe", "x", "Markdown"), ("a.md", "  \n", "empty"), ("a.md", b"\xff\xfe\x00", "UTF-8"),
    ("a.md", "x" * (pager_presets.PRESET_CAP_BYTES + 1), "larger"),
], ids=["not-markdown", "empty", "not-utf8", "too-large"])
def test_bad_uploads_are_refused(root, file, content, why):
    with pytest.raises(pager.PagerError, match=why):
        pager_presets.add(root, _file(root, file, content))
    assert pager_presets.names(root) == []


@pytest.mark.parametrize("bad", ["../x", "a b", "A", ""])
def test_a_name_cannot_leave_the_folder(root, bad):
    with pytest.raises(pager.PagerError):
        pager_presets.read(root, bad)


def test_names_made_from_awkward_file_names_are_valid():
    for stem in ("123 go!", "___", "Ünïcode plan", "x" * 90):
        assert pager._check_slot_name(pager_presets.slug(stem))


def test_send_to_an_agent_as_the_person(root):
    pager_presets.add(root, _file(root, "solo.md", "Work alone."))
    assert pager_presets.send(root, "solo", "lead")["sent_to"] == ["lead"]
    [page] = _mail(root, "lead")
    assert page["from"] == pager.OPERATOR_SLOT and page["trust"] == "human" and "Work alone." in page["body"]
    assert pager_presets.active_for(root, "lead") == "Work alone."
    assert pager_presets.active_for(root, "builder") == ""


def test_send_to_a_cluster_reaches_every_member(root):
    pager_presets.add(root, _file(root, "team.md", "Lead plans, builder builds."))
    assert sorted(pager_presets.send(root, "team", "crew")["sent_to"]) == ["builder", "lead"]
    assert pager_presets.active_for(root, "builder") == "Lead plans, builder builds."


def test_a_preset_too_long_for_a_page_is_sent_as_its_file(root):
    pager_presets.add(root, _file(root, "long.md", "step\n" * 4000))
    pager_presets.send(root, "long", "lead")
    body = _mail(root, "lead")[0]["body"]
    assert str(pager_presets.path_of(root, "long").resolve()) in body and len(body) < 1000
    assert pager_presets.active_for(root, "lead").count("step") == 4000


def test_removing_a_preset_stops_applying_it(root):
    pager_presets.add(root, _file(root, "solo.md", "Work alone."))
    pager_presets.send(root, "solo", "lead")
    assert pager_presets.remove(root, "solo") == ["lead"]
    assert pager_presets.active_for(root, "lead") == ""


def test_a_preset_is_never_sent_to_the_persons_own_inbox(root):
    pager_presets.add(root, _file(root, "solo.md", "Work alone."))
    with pytest.raises(pager.PagerError, match="reserved"):
        pager_presets.send(root, "solo", "operator")


def test_another_file_of_the_same_name_replaces_only_when_asked(root):
    pager_presets.add(root, _file(root, "a.md", "one"))
    pager_presets.add(root, _file(root, "a.md", "one"))  # the same text again is no change
    with pytest.raises(pager.PagerError, match="already"):
        pager_presets.add(root, _file(root, "a.md", "two"))
    pager_presets.add(root, _file(root, "a.md", "two"), replace=True)
    assert pager_presets.read(root, "a") == "two\n"


def test_unreadable_and_binary_files_are_refused(root):
    with pytest.raises(pager.PagerError, match="cannot read"):
        pager_presets.add(root, root / "missing.md")
    with pytest.raises(pager.PagerError, match="not a text file"):
        pager_presets.add(root, _file(root, "b.md", b"x\x00y"))


def test_a_removed_agents_preset_is_not_inherited(root):
    pager_presets.add(root, _file(root, "solo.md", "Work alone."))
    pager_presets.send(root, "solo", "lead")
    pager_onboard.remove_slot(root, "lead", operator_confirm=True, force=True)
    assert pager_presets.active_for(root, "lead") == ""
