"""Home → Update refreshes Hive-owned files without losing the user's choices."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from hive_planner.bootstrap import init_project
from hive_planner.config import RepoPaths
from hive_planner.launcher.service import run_project_bug_hunt_install, run_update_linked_repo
from hive_planner.pager_onboard import hooks_installed
from hive_planner.vendor_sync import same_content

HIVE = Path(__file__).resolve().parents[1]
GUIDE = "spec-kit-agent-integration.md"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    target = tmp_path / "proj"
    init_project(RepoPaths(root=HIVE), target, name="proj", agent_handoff="unified")
    assert _update(target)["ok"]
    return target


def _update(target: Path) -> dict:
    return run_update_linked_repo(target, hive_planner_root=HIVE)


def test_update_keeps_the_chosen_bug_hunt_settings(project: Path) -> None:
    assert run_project_bug_hunt_install(project, iterations=7, pause_seconds=3)["ok"]
    assert _update(project)["files_written"] == []
    packet = (project / ".hive" / "bug-hunt" / "AGENT_PROMPT.md").read_text(encoding="utf-8")
    assert "Stop after 7 committed fixes" in packet
    assert "This run's pause is 3 seconds" in packet


@pytest.mark.parametrize("rel", [GUIDE, ".cursor/rules/bug-hunt.mdc", ".cursor/rules/architecture.mdc"])
def test_update_keeps_a_copy_of_what_it_replaces(project: Path, rel: str) -> None:
    path = project / rel
    path.write_text(path.read_text(encoding="utf-8") + "\nMY EDIT\n", encoding="utf-8")
    result = _update(project)
    assert rel in result["files_written"]
    assert "MY EDIT" not in path.read_text(encoding="utf-8")
    assert "MY EDIT" in (project / result["backup_dir"] / rel).read_text(encoding="utf-8")


def test_nothing_replaced_means_no_backup(project: Path) -> None:
    assert "backup_dir" not in _update(project)
    assert not (project / ".hive" / "update-backups").exists()


def test_line_endings_alone_are_not_a_change(project: Path) -> None:
    for path in project.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".py", ".json", ".mdc"}:
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert _update(project)["files_written"] == []


def test_binary_files_must_match_exactly() -> None:
    assert same_content(b"a\r\n", b"a\n")
    assert not same_content(b"\x00a\r\n", b"\x00a\n")


def test_update_does_not_copy_python_cache(project: Path) -> None:
    assert not list(project.rglob("*.pyc"))


def test_read_only_file_is_explained(project: Path) -> None:
    path = project / GUIDE
    path.write_text("changed\n", encoding="utf-8")
    os.chmod(path, stat.S_IREAD)
    try:
        result = _update(project)
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    assert result["ok"] is False
    assert GUIDE in result["error"] and "try again" in result["error"]


def test_update_installs_the_pager_hooks_once(project: Path) -> None:
    # the fixture's update already ran once, so the hooks are in place before this test starts
    assert hooks_installed(project)
    assert _update(project)["pager"] == {"ok": True, "added": [], "repaired": []}


def test_update_warns_when_the_hook_scripts_are_missing(project: Path, tmp_path: Path, monkeypatch) -> None:
    # a packaged build has no checkout scripts: Update must still finish, and say why the hooks were not set up
    from hive_planner import pager_onboard

    monkeypatch.setattr(pager_onboard, "scripts_dir", lambda: tmp_path / "no-scripts-here")
    result = _update(project)
    assert result["pager"]["ok"] is False
    assert any("Pager hooks not installed" in w for w in result["warnings"])
    assert result["ok"] is True


def test_update_of_a_folder_that_is_not_a_project_writes_no_pager_hooks(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    result = _update(folder)
    assert result["ok"] is False
    assert "pager" not in result
    assert not (folder / ".claude").exists()


def test_update_leaves_a_broken_settings_file_alone_and_says_so(project: Path) -> None:
    settings = project / ".claude" / "settings.local.json"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text("{ this is not json", encoding="utf-8")
    result = _update(project)
    assert result["ok"] is True
    assert result["pager"] == {"ok": False}
    assert any("Pager hooks not installed" in w and "settings.local.json" in w for w in result["warnings"])
    assert settings.read_text(encoding="utf-8") == "{ this is not json"


def test_update_keeps_hooks_a_team_registered_in_the_shared_file(tmp_path: Path) -> None:
    from hive_planner.pager_onboard import install_hooks, settings_path

    target = tmp_path / "proj"
    init_project(RepoPaths(root=HIVE), target, name="proj", agent_handoff="unified")
    install_hooks(target, shared=True)
    shared_file = settings_path(target, True)
    before = shared_file.read_bytes()
    local = settings_path(target)
    local.unlink(missing_ok=True)
    result = _update(target)
    # the skill is not a settings file: it is still copied
    assert result["pager"] == {"ok": True, "added": [], "repaired": [], "shared": True, "skill": "added"}
    assert not local.exists()  # no second copy in the local file: each hook would run twice
    assert shared_file.read_bytes() == before  # and the team's file is not edited


def test_update_survives_a_claude_folder_that_is_really_a_file(tmp_path: Path) -> None:
    target = tmp_path / "proj"
    init_project(RepoPaths(root=HIVE), target, name="proj", agent_handoff="unified")
    (target / ".claude").write_text("not a folder", encoding="utf-8")
    result = _update(target)
    assert result["ok"] is True
    assert result["pager"] == {"ok": False}
    assert any("Pager hooks not installed" in w for w in result["warnings"])
    assert (target / ".claude").read_text(encoding="utf-8") == "not a folder"


SKILL = ".claude/skills/hive-pager/SKILL.md"


def test_update_copies_the_pager_skill_once(tmp_path: Path) -> None:
    """The hooks wake a chat; the skill is what tells a chat asked to join, page or leave which commands to run."""
    target = tmp_path / "proj"
    init_project(RepoPaths(root=HIVE), target, name="proj", agent_handoff="unified")
    assert not (target / SKILL).exists()
    first = _update(target)
    assert first["pager"]["skill"] == "added" and SKILL in first["files_written"]
    assert same_content((target / SKILL).read_bytes(), (HIVE / SKILL).read_bytes())
    again = _update(target)
    assert "skill" not in again["pager"] and again["files_written"] == []


def test_update_refreshes_an_edited_pager_skill_and_keeps_the_edit(project: Path) -> None:
    path = project / SKILL
    path.write_text(path.read_text(encoding="utf-8") + "\nMY EDIT\n", encoding="utf-8")
    result = _update(project)
    assert result["pager"]["skill"] == "updated" and SKILL in result["files_written"]
    assert "MY EDIT" not in path.read_text(encoding="utf-8")
    assert "MY EDIT" in (project / result["backup_dir"] / SKILL).read_text(encoding="utf-8")


def test_line_endings_alone_do_not_rewrite_the_pager_skill(project: Path) -> None:
    path = project / SKILL
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    before = path.read_bytes()
    assert "skill" not in _update(project)["pager"]
    assert path.read_bytes() == before


def test_update_without_working_hooks_copies_no_pager_skill(tmp_path: Path, monkeypatch) -> None:
    # a packaged build with no checkout has neither the hook scripts nor the skill: one warning, no failure
    from hive_planner import pager_onboard

    target = tmp_path / "proj"
    init_project(RepoPaths(root=HIVE), target, name="proj", agent_handoff="unified")
    monkeypatch.setattr(pager_onboard, "scripts_dir", lambda: tmp_path / "no-scripts-here")
    result = _update(target)
    assert result["ok"] is True and result["pager"] == {"ok": False}
    assert not (target / SKILL).exists()


def test_a_skill_that_cannot_be_written_is_a_warning_not_a_failure(project: Path, monkeypatch) -> None:
    from hive_planner import pager_onboard

    (project / SKILL).unlink()

    def refuse(path: Path, data: bytes) -> None:
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(pager_onboard, "_replace_whole", refuse)
    result = _update(project)
    assert result["ok"] is True and "skill" not in result["pager"]
    assert any("Pager skill not copied" in w for w in result["warnings"])

