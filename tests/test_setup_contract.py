"""Contract: whatever the handoff check asks for, setup can create.

A new requirement added to the check without something that creates it leaves every existing project stuck on
"Unified handoff incomplete". These tests walk the check's own list, so a new entry is covered automatically.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hive_planner.agent_handoff import (
    deploy_unified_agent_handoff,
    unified_handoff_artifacts,
    validate_unified_handoff,
)
from hive_planner.bootstrap import create_missing_handoff_files, init_project
from hive_planner.config import RepoPaths
from hive_planner.spec_drift import set_active_feature

SOURCE = RepoPaths(root=Path(__file__).resolve().parents[1])
RUNTIMES = ["ide", "headless"]
LANE = "Some_Lane"

SETUP_PATHS = {
    "add_missing_files": lambda target: init_project(SOURCE, target),
    "deploy_handoff": lambda target: deploy_unified_agent_handoff(SOURCE, target),
    "repair_on_open": lambda target: create_missing_handoff_files(SOURCE, target),
}


def _project(tmp_path: Path, runtime: str) -> Path:
    target = tmp_path / "project"
    init_project(SOURCE, target, cl_runtime=runtime)
    assert set_active_feature(RepoPaths(root=target), LANE).repaired
    init_project(SOURCE, target)
    assert validate_unified_handoff(target).missing == []
    return target


@pytest.mark.parametrize("runtime", RUNTIMES)
@pytest.mark.parametrize("setup", SETUP_PATHS)
def test_setup_recreates_everything_the_check_asks_for(tmp_path: Path, runtime: str, setup: str) -> None:
    target = _project(tmp_path, runtime)
    for rel in unified_handoff_artifacts(target):
        (target / rel).unlink()

    SETUP_PATHS[setup](target)

    assert validate_unified_handoff(target).missing == []


def test_repair_on_open_replaces_nothing(tmp_path: Path) -> None:
    target = _project(tmp_path, "ide")
    edited = target / "docs" / "cl-spec-integration.md"
    edited.write_text("mine\n", encoding="utf-8")
    marker = target / ".hive" / "spec-kit" / ".hive-overlay-rev"
    marker.write_text("0\n", encoding="utf-8")
    (target / "spec-kit-agent-integration.md").unlink()

    created, _warnings = create_missing_handoff_files(SOURCE, target)

    assert created == ["spec-kit-agent-integration.md"]
    assert edited.read_text(encoding="utf-8") == "mine\n"
    assert marker.read_text(encoding="utf-8") == "0\n"


def test_repair_on_open_does_not_hide_a_lost_overlay_marker(tmp_path: Path) -> None:
    target = _project(tmp_path, "ide")
    marker = target / ".hive" / "spec-kit" / ".hive-overlay-rev"
    marker.unlink()

    assert create_missing_handoff_files(SOURCE, target) == ([], [])
    assert not marker.exists()


def test_repair_on_open_leaves_other_folders_alone(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "START_HERE.md").write_text("my own file\n", encoding="utf-8")
    off = tmp_path / "off"
    init_project(SOURCE, off, agent_handoff="off")

    assert create_missing_handoff_files(SOURCE, plain) == ([], [])
    assert create_missing_handoff_files(SOURCE, off) == ([], [])
    assert [path.name for path in plain.iterdir()] == ["START_HERE.md"]
