"""Home → Update refreshes Hive-owned files without losing the user's choices."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from hive_planner.bootstrap import _PLACEHOLDER_LINES, _is_placeholder, init_project
from hive_planner.ci_handoff import run_ci_check
from hive_planner.config import RepoPaths
from hive_planner.launcher.service import run_project_bug_hunt_install, run_update_linked_repo
from hive_planner.pager_onboard import hooks_installed
from hive_planner.spec_drift import spec_creation_gaps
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



EXAMPLE_SPEC = "docs/specs/example-feature/spec.md"
# The placeholder as projects set up before the spec template sections existed still have it.
OLD_PLACEHOLDER = """# Spec: example-feature

## What

Replace this spec with the first real feature for your project.

## Out of scope

MY OWN NOTE
"""


def _spec_gaps(target: Path) -> list[str]:
    return spec_creation_gaps(RepoPaths(root=target), "example-feature", include_active=False)


def test_update_completes_an_old_placeholder_spec(project: Path) -> None:
    path = project / EXAMPLE_SPEC
    path.write_text(OLD_PLACEHOLDER, encoding="utf-8")
    assert len(_spec_gaps(project)) == 3
    result = _update(project)
    text = path.read_text(encoding="utf-8")
    assert all(line in text for line in OLD_PLACEHOLDER.splitlines())
    assert _spec_gaps(project) == []
    assert EXAMPLE_SPEC in result["files_written"] and EXAMPLE_SPEC not in result["files_kept"]
    assert (project / result["backup_dir"] / EXAMPLE_SPEC).read_text(encoding="utf-8") == OLD_PLACEHOLDER
    again = _update(project)
    assert again["files_written"] == [] and path.read_text(encoding="utf-8") == text


def test_update_adds_only_the_sections_that_are_missing(project: Path) -> None:
    path = project / EXAMPLE_SPEC
    path.write_text(OLD_PLACEHOLDER + "\n## Assumptions\n\n- MY ASSUMPTION\n", encoding="utf-8")
    _update(project)
    text = path.read_text(encoding="utf-8")
    assert text.count("## Assumptions") == 1 and "MY ASSUMPTION" in text
    assert _spec_gaps(project) == []


def test_update_keeps_the_placeholders_line_endings(project: Path) -> None:
    path = project / EXAMPLE_SPEC
    path.write_bytes(OLD_PLACEHOLDER.replace("\n", "\r\n").encode("utf-8"))
    _update(project)
    data = path.read_bytes()
    assert b"## Assumptions" in data and data.count(b"\n") == data.count(b"\r\n")


@pytest.mark.parametrize(
    "data",
    [
        b"# Spec: example-feature\n\n## What\n\nMy real feature.\n",
        b"\xff\xfe\x00 not text",
    ],
)
def test_update_leaves_a_spec_that_is_not_the_placeholder(project: Path, data: bytes) -> None:
    path = project / EXAMPLE_SPEC
    path.write_bytes(data)
    result = _update(project)
    assert path.read_bytes() == data
    assert EXAMPLE_SPEC in result["files_kept"]

# The four example files as the first Hive Planner projects got them.
FIRST_PLACEHOLDERS = {
    "docs/delta/20_micro/example-feature.md": "# Feature Micro Brief: example-feature\n\n**Hook:** `spec.flow`\n\n"
    "## Feature Name\n\nExample feature — replace with your first real feature.\n",
    EXAMPLE_SPEC: OLD_PLACEHOLDER,
    "docs/specs/example-feature/plan.md": "# Plan: example-feature\n\n## Approach\n\n"
    "Describe technical approach after spec review.\n",
    "docs/specs/example-feature/tasks.md": "# Tasks: example-feature\n\n## Task 1\n\n"
    "- [ ] Rename `example-feature` to your feature id\n",
}


def _health(target: Path) -> list[str]:
    steps = run_ci_check(RepoPaths(root=target)).steps
    return [f"{s.name}: {s.detail}" for s in steps if s.name in ("handoff-artifacts", "spec-drift") and not s.ok]


def test_update_makes_the_first_placeholders_pass_the_health_check(project: Path) -> None:
    for rel, text in FIRST_PLACEHOLDERS.items():
        (project / rel).write_text(text, encoding="utf-8")
    assert _health(project)
    result = _update(project)
    assert _health(project) == []
    for rel, text in FIRST_PLACEHOLDERS.items():
        assert rel in result["files_written"] and rel not in result["files_kept"]
        assert (project / result["backup_dir"] / rel).read_text(encoding="utf-8") == text
    assert _update(project)["files_written"] == []


def test_update_leaves_rewritten_example_files(project: Path) -> None:
    mine = {rel: f"# Mine\n\n{rel}\n".encode() for rel in FIRST_PLACEHOLDERS}
    for rel, data in mine.items():
        (project / rel).write_bytes(data)
    _update(project)
    assert {rel: (project / rel).read_bytes() for rel in mine} == mine


def test_the_current_placeholders_are_recognised(project: Path) -> None:
    for rel in _PLACEHOLDER_LINES:
        assert _is_placeholder(rel, (project / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "text",
    [
        "# Spec: billing\n\n## What\n\nReplace this spec with the first real feature for your project.\n",
        '# Spec: example-feature\n\nWe removed "Replace this spec with the first real feature for your project."\n',
        "# Spec: example-feature\n\n```\nReplace this spec with the first real feature for your project.\n```\n",
    ],
)
def test_a_spec_that_only_quotes_the_placeholder_line_is_left_alone(project: Path, text: str) -> None:
    (project / EXAMPLE_SPEC).write_text(text, encoding="utf-8")
    _update(project)
    assert (project / EXAMPLE_SPEC).read_text(encoding="utf-8") == text


def test_update_appends_nothing_into_an_unclosed_code_block(project: Path) -> None:
    path = project / EXAMPLE_SPEC
    path.write_text(OLD_PLACEHOLDER + "\n```\nnever closed\n", encoding="utf-8")
    _update(project)
    first = path.read_bytes()
    assert b"## Assumptions" not in first and first.rstrip().endswith(b"never closed")
    assert _update(project)["files_written"] == [] and path.read_bytes() == first


def test_a_read_only_placeholder_is_explained(project: Path) -> None:
    path = project / EXAMPLE_SPEC
    path.write_text(OLD_PLACEHOLDER, encoding="utf-8")
    os.chmod(path, stat.S_IREAD)
    try:
        result = _update(project)
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    assert result["ok"] is False
    assert "spec.md" in result["error"] and "try again" in result["error"]
    assert path.read_text(encoding="utf-8") == OLD_PLACEHOLDER


def test_update_keeps_front_matter_first(project: Path) -> None:
    path = project / "docs/specs/example-feature/plan.md"
    front = "---\nowner: me\n---\n"
    path.write_text(front + FIRST_PLACEHOLDERS["docs/specs/example-feature/plan.md"], encoding="utf-8")
    _update(project)
    text = path.read_text(encoding="utf-8")
    assert text.startswith(front) and "planning-rosetta-stone" in text


@pytest.mark.skipif(os.name != "nt", reason="uses a Windows junction")
def test_update_does_not_write_through_a_link_that_leaves_the_project(project: Path, tmp_path: Path) -> None:
    folder = project / "docs" / "specs" / "example-feature"
    outside = tmp_path / "outside"
    folder.rename(outside)
    (outside / "spec.md").write_text(OLD_PLACEHOLDER, encoding="utf-8")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(folder), str(outside)], check=True, capture_output=True)
    try:
        _update(project)
        assert (outside / "spec.md").read_text(encoding="utf-8") == OLD_PLACEHOLDER
    finally:
        os.rmdir(folder)
