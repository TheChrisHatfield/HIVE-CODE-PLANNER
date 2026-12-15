"""Home → Update keeps up as Hive Planner grows: new, changed and retired files all reach a project."""
from __future__ import annotations

import glob
import json
import re
import shutil
from pathlib import Path

import pytest

from hive_planner import __version__
from hive_planner.agnostic_loop import install_agnostic_loop
from hive_planner.bootstrap import _bootstrap_rule_names, init_project
from hive_planner.config import RepoPaths
from hive_planner.ground_truth_mine import install_ground_truth_mine
from hive_planner.implementation_loop import (
    install_implementation_loop,
    render_cursor_command,
    render_role_coordinator,
)
from hive_planner.launcher.service import run_deploy_agent_handoff, run_update_linked_repo
from hive_planner.vendor_sync import same_content

HIVE = Path(__file__).resolve().parents[1]
PACKAGE = HIVE / "src" / "hive_planner"
KIT = ".hive/spec-kit"


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A copy of Hive's source that a test can add to and delete from."""
    root = tmp_path / "hive"
    shutil.copytree(HIVE / ".cursor" / "rules", root / ".cursor" / "rules")
    shutil.copytree(HIVE / "starter-kit", root / "starter-kit")
    (root / "docs").mkdir()
    shutil.copy2(HIVE / "docs" / "cl-spec-integration.md", root / "docs")
    templates = PACKAGE / "vendor_templates"
    for name in ("spec-kit", "continual-learning"):
        shutil.copytree(
            templates / name,
            root / "vendor" / "patches" / name,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    shutil.copy2(templates / "manifest.json", root / "vendor" / "manifest.json")
    return root


@pytest.fixture
def project(tmp_path: Path, source: Path) -> Path:
    target = tmp_path / "proj"
    init_project(RepoPaths(root=HIVE), target, name="proj", agent_handoff="unified")
    _update(target, source)
    return target


def _update(target: Path, source: Path = HIVE) -> dict:
    result = run_update_linked_repo(target, hive_planner_root=source)
    assert result["ok"], result
    return result


def test_new_and_changed_files_arrive(project: Path, source: Path) -> None:
    kit = source / "vendor" / "patches" / "spec-kit"
    (kit / "templates" / "added-later.md").write_text("added\n", encoding="utf-8")
    (kit / "WORKFLOW.md").write_text("changed\n", encoding="utf-8")
    _update(project, source)
    assert (project / KIT / "templates" / "added-later.md").is_file()
    assert (project / KIT / "WORKFLOW.md").read_text(encoding="utf-8") == "changed\n"


def test_retired_file_is_removed_and_kept_as_a_copy(project: Path, source: Path) -> None:
    rel = "templates/commands/hive-post-tasks.md"
    mine = project / KIT / "templates" / "my-own.md"
    mine.write_text("mine\n", encoding="utf-8")
    (source / "vendor" / "patches" / "spec-kit" / rel).unlink()
    result = _update(project, source)
    assert not (project / KIT / rel).exists()
    assert not (project / KIT / "templates" / "commands").exists()  # no empty folder left
    assert result["files_removed"] == [f"{KIT}/{rel}"]
    assert (project / result["backup_dir"] / KIT / rel).is_file()
    assert mine.is_file()  # Hive never removes a file it did not put there
    assert _update(project, source)["files_written"] == []


def test_record_cannot_point_outside_the_overlay(project: Path, source: Path) -> None:
    record = project / KIT / ".hive-overlay-files"
    record.write_text(record.read_text(encoding="utf-8") + "../../START_HERE.md\n", encoding="utf-8")
    _update(project, source)
    assert (project / "START_HERE.md").is_file()


def test_installed_features_are_refreshed(project: Path, source: Path) -> None:
    install_implementation_loop(project, "1-pack")
    install_agnostic_loop(project)
    install_ground_truth_mine(project)
    assert _update(project, source)["files_written"] == []
    stale = [
        ".cursor/rules/implementation-loop.mdc",
        ".cursor/commands/agnostic-loop.md",
        ".cursor/commands/ground-truth-on-mine.md",
    ]
    for rel in stale:
        (project / rel).write_text("OLD\n", encoding="utf-8")
    result = _update(project, source)
    assert sorted(result["files_written"]) == sorted(stale)
    for rel in stale:
        assert (project / rel).read_text(encoding="utf-8") != "OLD\n"
        assert (project / result["backup_dir"] / rel).read_text(encoding="utf-8") == "OLD\n"


def test_update_sets_up_the_controls_loops_and_nothing_else(project: Path) -> None:
    for name in ("implementation-loop", "agnostic-loop", "bug-hunt"):
        assert (project / ".cursor" / "commands" / f"{name}.md").is_file()
    assert not (project / ".cursor" / "commands" / "ground-truth-on-mine.md").exists()
    assert _update(project, source=HIVE)["added_loops"] == []  # already there: not added twice


def test_update_names_the_loops_it_added_and_deploy_adds_none(tmp_path: Path, source: Path) -> None:
    target = tmp_path / "bare"
    init_project(RepoPaths(root=HIVE), target, name="bare", agent_handoff="unified")
    deployed = run_deploy_agent_handoff(target, hive_planner_root=source)
    assert deployed["ok"], deployed
    assert not (target / ".cursor" / "commands" / "agnostic-loop.md").exists()
    assert _update(target, source)["added_loops"] == ["Code Spec", "Agnostic loop", "Bug hunt light"]


def test_update_keeps_the_installed_team_size(project: Path, source: Path) -> None:
    install_implementation_loop(project, "4-pack", force_pack=True)
    assert _update(project, source)["added_loops"] == []
    state = project / ".hive" / "implementation-loop" / "state.json"
    assert '"pack": "4-pack"' in state.read_text(encoding="utf-8")


def test_broken_feature_is_reported_and_the_rest_still_updates(project: Path, source: Path) -> None:
    install_implementation_loop(project, "1-pack")
    (project / ".hive" / "implementation-loop" / "state.json").write_text("{", encoding="utf-8")
    result = _update(project, source)
    assert any("Implementation loop was not updated" in line for line in result["warnings"])


def test_retired_rule_is_removed_but_not_the_users_own(project: Path, source: Path) -> None:
    rules = project / ".cursor" / "rules"
    (rules / "shipped-before.mdc").write_text("old\n", encoding="utf-8")
    record = rules / ".hive-overlay-files"
    record.write_text(record.read_text(encoding="utf-8") + "shipped-before.mdc\n", encoding="utf-8")
    (rules / "my-own.mdc").write_text("mine\n", encoding="utf-8")
    _update(project, source)
    assert not (rules / "shipped-before.mdc").exists()
    assert (rules / "my-own.mdc").is_file()


def test_update_leaves_loop_commands_alone(project: Path, source: Path) -> None:
    (project / "Makefile").write_text("test:\n\ttrue\n", encoding="utf-8")
    install_implementation_loop(project, "1-pack")
    commands = project / ".hive" / "implementation-loop" / "commands.json"
    cleared = json.dumps({"build": "", "test:quick": "", "test:full": "", "push": False})
    commands.write_text(cleared, encoding="utf-8")
    _update(project, source)
    assert commands.read_text(encoding="utf-8") == cleared


def test_installer_that_fails_halfway_still_keeps_a_copy(
    project: Path, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hive_planner import implementation_loop

    install_implementation_loop(project, "1-pack")
    rel = ".cursor/rules/implementation-loop.mdc"
    (project / rel).write_text("MINE\n", encoding="utf-8")

    def half_done(root: Path, pack: str) -> None:
        (root / rel).write_text("half\n", encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr(implementation_loop, "install_implementation_loop", half_done)
    result = _update(project, source)
    assert (project / result["backup_dir"] / rel).read_text(encoding="utf-8") == "MINE\n"


def test_feature_files_keep_their_line_endings(project: Path, source: Path) -> None:
    install_ground_truth_mine(project)
    command = project / ".cursor" / "commands" / "ground-truth-on-mine.md"
    command.write_bytes(command.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    before = command.read_bytes()
    assert _update(project, source)["files_written"] == []
    assert command.read_bytes() == before


@pytest.mark.parametrize(
    "rel", [".cursor/rules/bug-hunt.mdc", ".cursor/hooks/bug_hunt_continue.py", ".cursor/rules/implementation-loop.mdc"]
)
def test_a_full_disk_while_reinstalling_loses_nothing(
    project: Path, source: Path, monkeypatch: pytest.MonkeyPatch, rel: str
) -> None:
    install_implementation_loop(project, "1-pack")
    (project / rel).write_text("# MINE\n", encoding="utf-8")
    real_replace = Path.replace

    def full_disk(self: Path, to: Path):
        if Path(to).name == "bug-hunt.md" or Path(to).name == "implementation-loop.md":
            raise OSError(28, "No space left on device", str(to))
        return real_replace(self, to)

    (project / ".cursor" / "commands" / Path(rel).name.replace(".mdc", ".md")).write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(Path, "replace", full_disk)
    run_update_linked_repo(project, hive_planner_root=source)
    copies = [project / rel, *project.glob(f".hive/update-backups/*/{rel}")]
    assert any(c.is_file() and "# MINE" in c.read_text(encoding="utf-8") for c in copies)


def test_a_removed_feature_stays_removed(project: Path, source: Path) -> None:
    install_implementation_loop(project, "1-pack")
    command = project / ".cursor" / "commands" / "implementation-loop.md"
    rule = project / ".cursor" / "rules" / "implementation-loop.mdc"
    command.unlink()
    rule.unlink()
    _update(project, source)
    assert not command.exists() and not rule.exists()


def test_update_records_the_hive_version_that_ran(project: Path, source: Path) -> None:
    profile = project / ".hive" / "project.json"
    data = json.loads(profile.read_text(encoding="utf-8"))
    assert data["hive_planner_version"] == __version__
    data["hive_planner_version"] = "0.9.0"
    profile.write_text(json.dumps(data), encoding="utf-8")
    _update(project, source)
    assert json.loads(profile.read_text(encoding="utf-8"))["hive_planner_version"] == __version__


# --- guards: these fail when something is added that Update would miss ---


def test_the_two_version_numbers_agree() -> None:
    text = (HIVE / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "(.+)"', text, re.M).group(1) == __version__


def test_every_packaged_rule_is_deployed() -> None:
    packaged = {p.name for p in (PACKAGE / "bootstrap_templates" / ".cursor" / "rules").glob("*.mdc")}
    assert set(_bootstrap_rule_names(spec_kit=True, continual_learning=True)) == packaged


def test_every_installer_is_known_to_update() -> None:
    found = set()
    for path in PACKAGE.glob("*.py"):
        found.update(re.findall(r"^def (install_\w+)\(\s*root: Path", path.read_text(encoding="utf-8"), re.M))
    handled = {
        "install_bug_hunt",  # always refreshed
        "install_implementation_loop",  # _installed_features
        "install_agnostic_loop",  # _installed_features
        "install_ground_truth_mine",  # _installed_features
        "install_hooks",  # pager hooks run from Hive's own scripts, nothing is copied
        "install_skill",  # the pager skill: Update copies it after the hooks (service._update_pager_files)
        "install_guides",  # the pager rule and command for any IDE (service._update_pager_files)
    }
    assert found == handled, "New installer: add it to bootstrap._installed_features, then list it here"


def _packaged_copies() -> list[tuple[Path, Path]]:
    templates = PACKAGE / "bootstrap_templates"
    pairs = [
        (templates / "spec-kit-agent-integration.md", HIVE / "starter-kit" / "spec-kit-agent-integration.md"),
        (templates / "cl-spec-integration.md", HIVE / "docs" / "cl-spec-integration.md"),
        (templates / ".cursor" / "hooks" / "hive_workspace_open.py", HIVE / ".cursor" / "hooks" / "hive_workspace_open.py"),
    ]
    pairs += [(p, HIVE / ".cursor" / "rules" / p.name) for p in (templates / ".cursor" / "rules").glob("*.mdc")]
    plugin = PACKAGE / "vendor_templates" / "continual-learning"
    live = HIVE / ".cursor" / "plugins" / "hive-continual-learning"
    pairs += [
        (p, live / p.relative_to(plugin))
        for p in plugin.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ]
    return pairs


def test_packaged_copies_match_the_source() -> None:
    """The installed app deploys the packaged copy, so it must not fall behind."""
    stale = [
        packaged.relative_to(HIVE).as_posix()
        for packaged, live in _packaged_copies()
        if not live.is_file() or not same_content(packaged.read_bytes(), live.read_bytes())
    ]
    assert stale == []


def test_installed_package_includes_every_template_file() -> None:
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+
    config = tomllib.loads((HIVE / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = config["tool"]["setuptools"]["package-data"]["hive_planner"]
    shipped = {
        Path(match).as_posix()
        for pattern in patterns
        for match in glob.glob(pattern, root_dir=PACKAGE, recursive=True)
    }
    wanted = {
        p.relative_to(PACKAGE).as_posix()
        for folder in ("bootstrap_templates", "vendor_templates", "browser_extension")
        for p in (PACKAGE / folder).rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    assert sorted(wanted - shipped) == []


def test_update_brings_the_current_code_spec_text(project: Path, source: Path) -> None:
    """An older CodeSpec install gets this Hive's role text, and keeps its progress and commands."""
    install_implementation_loop(project, "1-pack")
    loop = project / ".hive" / "implementation-loop"
    state = json.loads((loop / "state.json").read_text(encoding="utf-8"))
    state.update(feature="some-feature", status="running", current_task="T007", round_trips=3)
    (loop / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (loop / "commands.json").write_text(
        json.dumps({"build": "mine", "test:quick": "", "test:full": "mine too", "push": False}), encoding="utf-8"
    )
    stale = [
        ".hive/implementation-loop/roles/coordinator.md",
        ".cursor/commands/implementation-loop.md",
        ".cursor/rules/implementation-loop.mdc",
    ]
    for rel in stale:
        (project / rel).write_text("an older Hive wrote this\n", encoding="utf-8")
    kept = {name: (loop / name).read_bytes() for name in ("state.json", "commands.json")}

    result = _update(project, source)

    assert set(stale) <= set(result["files_written"])
    coordinator = (project / stale[0]).read_text(encoding="utf-8")
    assert same_content(coordinator.encode(), render_role_coordinator("1-pack").encode())
    assert "feature_lock" in coordinator  # R14 reaches the project
    assert same_content((project / stale[1]).read_bytes(), render_cursor_command("1-pack").encode())
    for name, before in kept.items():
        assert (loop / name).read_bytes() == before, name
    for rel in stale:
        assert (project / result["backup_dir"] / rel).read_text(encoding="utf-8") == "an older Hive wrote this\n"
    assert _update(project, source)["files_written"] == []  # a second Update has nothing left to do


def test_update_refreshes_code_spec_when_its_progress_file_is_gone(project: Path, source: Path) -> None:
    """A clone that keeps `.hive` out of git has the command but no state.json. It keeps its team size."""
    install_implementation_loop(project, "4-pack", force_pack=True)
    loop = project / ".hive" / "implementation-loop"
    shutil.rmtree(loop)
    (project / ".cursor/rules/implementation-loop.mdc").write_text("an older Hive wrote this\n", encoding="utf-8")

    result = _update(project, source)

    assert not result["warnings"], result["warnings"]
    assert result["added_loops"] == []
    assert "an older Hive" not in (project / ".cursor/rules/implementation-loop.mdc").read_text(encoding="utf-8")
    assert json.loads((loop / "state.json").read_text(encoding="utf-8"))["pack"] == "4-pack"
    assert (loop / "roles" / "coder.md").is_file()


def test_update_keeps_four_roles_when_nothing_names_the_team(project: Path, source: Path) -> None:
    """No state.json and an edited command heading: the coder's role file still says four roles."""
    install_implementation_loop(project, "4-pack", force_pack=True)
    loop = project / ".hive" / "implementation-loop"
    (loop / "state.json").unlink()
    command = project / ".cursor/commands/implementation-loop.md"
    command.write_text(
        command.read_text(encoding="utf-8").replace("# Implementation loop (4-pack)", "# Implementation loop"),
        encoding="utf-8",
    )

    result = _update(project, source)

    assert json.loads((loop / "state.json").read_text(encoding="utf-8"))["pack"] == "4-pack"
    assert (loop / "roles" / "coder.md").is_file()
    assert not result.get("files_removed")


def test_update_that_ends_incomplete_still_refreshes_the_copies_for_other_agents(
    project: Path, source: Path
) -> None:
    """The rule is rewritten before the unrelated failure, so its copy must not be left behind."""
    from hive_planner.implementation_loop import render_cursor_rule
    from hive_planner.launcher import ide_agent_files

    install_implementation_loop(project, "1-pack")
    rule = project / ".cursor/rules/implementation-loop.mdc"
    rule.write_text(render_cursor_rule().replace("# Implementation loop trigger", "# OLD"), encoding="utf-8")
    assert ide_agent_files.write_agent_files(project, "claude")["ok"]
    copy = project / ".claude/rules/implementation-loop.md"
    assert "# OLD" in copy.read_text(encoding="utf-8")
    agents = project / "AGENTS.md"
    agents.write_text(
        agents.read_text(encoding="utf-8").replace("**example-feature**", "**ghost-feature**"), encoding="utf-8"
    )
    # A folder where a lane file belongs: the one gap Update cannot fill.
    (project / "docs/delta/20_micro/ghost-feature.md").mkdir(parents=True)

    result = run_update_linked_repo(project, hive_planner_root=source)

    assert result["ok"] is False
    assert "# OLD" not in rule.read_text(encoding="utf-8")
    assert "# OLD" not in copy.read_text(encoding="utf-8")


def test_a_file_that_cannot_be_replaced_leaves_no_stray_copy(project: Path, source: Path) -> None:
    import os
    import stat

    install_implementation_loop(project, "1-pack")
    role = project / ".hive/implementation-loop/roles/coordinator.md"
    role.write_text("an older Hive wrote this\n", encoding="utf-8")
    os.chmod(role, stat.S_IREAD)
    try:
        result = _update(project, source)
    finally:
        os.chmod(role, stat.S_IWRITE | stat.S_IREAD)

    if role.read_text(encoding="utf-8") == "an older Hive wrote this\n":  # where read-only stops a replace
        assert any("Implementation loop was not updated" in line for line in result["warnings"])
    assert not role.with_name("coordinator.md.tmp").exists()
    assert not any(rel.endswith(".tmp") for rel in result["files_written"])
