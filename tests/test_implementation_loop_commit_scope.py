"""The loop commit takes the task's files and nothing else."""

from __future__ import annotations

from pathlib import Path

import pytest

from hive_planner.implementation_loop import (
    CoordinatorError,
    assess_implementation_readiness,
    coordinator_commit,
    coordinator_handoff,
    coordinator_start,
)
from test_implementation_loop_coordinator import (  # noqa: F401 - loop_root is a fixture
    _git,
    _install_ready,
    _pass_roles_to_reviewer,
    loop_root,
)


def _head_files(root: Path) -> set[str]:
    return set(_git(root, "show", "--name-only", "--no-renames", "--format=", "HEAD").stdout.split())


def _start(root: Path) -> None:
    for name in ("old.py", "gone.py"):
        (root / name).write_text(f"# {name}\n" * 5, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "files")
    _install_ready(root)
    assert coordinator_start(root, "feature-x").ok


def test_commit_leaves_files_that_were_already_staged(loop_root: Path) -> None:
    _install_ready(loop_root)
    (loop_root / "docs" / "ideas.md").write_text("mine\n", encoding="utf-8")
    _git(loop_root, "add", "docs/ideas.md")
    assert coordinator_start(loop_root, "feature-x").ok
    (loop_root / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    _git(loop_root, "add", "-f", ".env")
    (loop_root / "work.py").write_text("x = 1\n", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    assert coordinator_commit(loop_root).ok

    files = _head_files(loop_root)
    assert "work.py" in files
    assert not files & {".env", "docs/ideas.md"}
    still_staged = _git(loop_root, "diff", "--cached", "--name-only").stdout.split()
    assert {".env", "docs/ideas.md"} <= set(still_staged)


def test_commit_takes_a_file_removed_with_git_rm(loop_root: Path) -> None:
    _start(loop_root)
    _git(loop_root, "rm", "-q", "gone.py")
    _pass_roles_to_reviewer(loop_root)

    assert coordinator_commit(loop_root).ok
    assert "gone.py" in _head_files(loop_root)
    assert not _git(loop_root, "ls-files", "gone.py").stdout


def test_commit_takes_both_sides_of_a_git_mv(loop_root: Path) -> None:
    _start(loop_root)
    _git(loop_root, "mv", "old.py", "new.py")
    _pass_roles_to_reviewer(loop_root)

    assert coordinator_commit(loop_root).ok
    assert {"old.py", "new.py"} <= _head_files(loop_root)
    assert _git(loop_root, "ls-files", "old.py", "new.py").stdout.split() == ["new.py"]


def test_commit_reads_bracket_names_literally(loop_root: Path) -> None:
    for name in ("a.py", "[a].py"):
        (loop_root / name).write_text("before\n", encoding="utf-8")
    _git(loop_root, "add", "-A")
    _git(loop_root, "commit", "-m", "files")
    _install_ready(loop_root)
    (loop_root / "a.py").write_text("the human's edit\n", encoding="utf-8")
    assert coordinator_start(loop_root, "feature-x", allow_dirty=True).ok
    (loop_root / "[a].py").write_text("after\n", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    assert coordinator_commit(loop_root).ok

    files = _head_files(loop_root)
    assert "[a].py" in files
    assert "a.py" not in files


def test_second_start_keeps_the_task_work_in_the_commit(loop_root: Path) -> None:
    _install_ready(loop_root)
    assert coordinator_start(loop_root, "feature-x").ok
    (loop_root / "work.py").write_text("x = 1", encoding="utf-8")

    again = coordinator_start(loop_root, "feature-x", allow_dirty=True)

    assert "work.py" in again.detail
    _pass_roles_to_reviewer(loop_root)
    assert coordinator_commit(loop_root).ok
    assert "work.py" in _head_files(loop_root)


def test_second_start_still_leaves_earlier_edits_out(loop_root: Path) -> None:
    _install_ready(loop_root)
    (loop_root / "theirs.py").write_text("before the loop", encoding="utf-8")
    assert coordinator_start(loop_root, "feature-x", allow_dirty=True).ok
    (loop_root / "work.py").write_text("x = 1", encoding="utf-8")
    assert coordinator_start(loop_root, "feature-x", allow_dirty=True).ok
    _pass_roles_to_reviewer(loop_root)

    assert coordinator_commit(loop_root).ok

    files = _head_files(loop_root)
    assert "work.py" in files
    assert "theirs.py" not in files


def test_handoff_refuses_a_role_that_does_not_exist(loop_root: Path) -> None:
    _install_ready(loop_root)
    assert coordinator_start(loop_root, "feature-x").ok

    with pytest.raises(CoordinatorError, match="role must be"):
        coordinator_handoff(loop_root, "code")

    assert coordinator_handoff(loop_root, "Coder").round_trips == 1


def test_commit_during_a_merge_says_what_to_do_and_keeps_the_box_open(loop_root: Path) -> None:
    _install_ready(loop_root)
    assert coordinator_start(loop_root, "feature-x").ok
    head = _git(loop_root, "rev-parse", "HEAD").stdout.strip()
    (loop_root / ".git" / "MERGE_HEAD").write_text(head, encoding="utf-8")
    (loop_root / "work.py").write_text("x = 1", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    with pytest.raises(CoordinatorError, match="merge is in progress"):
        coordinator_commit(loop_root)

    tasks = (loop_root / "docs/specs/feature-x/tasks.md").read_text(encoding="utf-8")
    assert "- [ ] T001" in tasks


def test_status_of_another_feature_does_not_show_this_loops_task(loop_root: Path) -> None:
    _install_ready(loop_root)
    assert coordinator_start(loop_root, "feature-x").ok

    assert assess_implementation_readiness(loop_root, "feature-x").current_task == "T001"
    other = assess_implementation_readiness(loop_root, "feature-y")
    assert other.current_task == ""
    assert other.state_status == "running"


# --- R14: feature lock --------------------------------------------------------------------------

LOCK_PLAN = (
    "# plan\n\n## File targets\n\n| File | Change |\n|------|--------|\n"
    "| `src/ok.py` | implement |\n| `tests/test_ok*.py` | tests |\n| `config/` | settings |\n"
)


def _lock(root: Path, plan: str = LOCK_PLAN) -> None:
    """Give feature-x a File targets table, committed, so the plan itself is not a changed file."""
    _install_ready(root)
    (root / "docs/specs/feature-x/plan.md").write_text(plan, encoding="utf-8")
    (root / "src").mkdir()
    (root / "src/ok.py").write_text("x = 0\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "plan names the files")


def _no_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_root: Path) -> tuple[bool, list[str]]:
        raise AssertionError("a locked feature must not run the dirty-scope preflight")

    monkeypatch.setattr("hive_planner.implementation_loop._dirty_scope_preflight", refuse)


def test_locked_start_ignores_changed_files_outside_the_feature(
    loop_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lock(loop_root)
    _no_preflight(monkeypatch)
    # each of these stops an unlocked start: executable source, and a secret-named file
    (loop_root / "scratch.py").write_text("print(1)\n", encoding="utf-8")
    (loop_root / ".env").write_text("TOKEN=redacted\n", encoding="utf-8")

    started = coordinator_start(loop_root, "feature-x")

    assert started.ok is True
    assert started.feature_lock is True
    assert started.dirty_confidence_tier == "high"
    assert started.dirty_auto_start is True
    assert set(started.unrelated_dirty) == {"scratch.py", ".env"}
    assert started.to_dict()["feature_lock"] is True


def test_same_changed_files_still_block_a_feature_that_is_not_locked(loop_root: Path) -> None:
    _install_ready(loop_root)  # no File targets table
    (loop_root / ".env").write_text("TOKEN=redacted\n", encoding="utf-8")

    with pytest.raises(CoordinatorError, match="low-confidence dirty") as refused:
        coordinator_start(loop_root, "feature-x")

    assert refused.value.fields["feature_lock"] is False
    assert assess_implementation_readiness(loop_root, "feature-x").feature_lock is False


def test_status_reports_the_lock(loop_root: Path) -> None:
    _lock(loop_root)
    assert assess_implementation_readiness(loop_root, "feature-x").to_dict()["feature_lock"] is True


def test_locked_commit_takes_a_feature_file_that_was_already_changed(loop_root: Path) -> None:
    _lock(loop_root)
    (loop_root / "src/ok.py").write_text("x = 1  # edited before the loop began\n", encoding="utf-8")
    (loop_root / "theirs.py").write_text("someone else\n", encoding="utf-8")
    assert coordinator_start(loop_root, "feature-x").ok
    (loop_root / "src/ok.py").write_text("x = 2  # the task\n", encoding="utf-8")
    (loop_root / "tests").mkdir()
    (loop_root / "tests/test_ok_more.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    report = coordinator_commit(loop_root)

    files = _head_files(loop_root)
    assert report.ok and report.feature_lock is True
    assert {"src/ok.py", "tests/test_ok_more.py"} <= files  # the pattern row covers the new test
    assert "theirs.py" not in files
    assert report.outside_scope == [] and report.detail == ""
    assert _git(loop_root, "show", "HEAD:src/ok.py").stdout == "x = 2  # the task\n"


def test_unlocked_commit_still_leaves_a_file_changed_before_start(loop_root: Path) -> None:
    """The negative control for the test above: without the table, the old rule holds."""
    _install_ready(loop_root)
    (loop_root / "src").mkdir()
    (loop_root / "src/ok.py").write_text("x = 0\n", encoding="utf-8")
    _git(loop_root, "add", "-A")
    _git(loop_root, "commit", "-m", "file")
    (loop_root / "src/ok.py").write_text("x = 1\n", encoding="utf-8")
    report_start = coordinator_start(loop_root, "feature-x", allow_dirty=True)
    assert report_start.feature_lock is False
    (loop_root / "work.py").write_text("y = 1\n", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    report = coordinator_commit(loop_root)

    assert report.feature_lock is False and report.outside_scope == []
    assert "src/ok.py" not in _head_files(loop_root)


def test_locked_commit_leaves_and_names_files_outside_the_feature(loop_root: Path) -> None:
    _lock(loop_root)
    (loop_root / "theirs.py").write_text("before the loop\n", encoding="utf-8")
    assert coordinator_start(loop_root, "feature-x").ok
    (loop_root / "src/ok.py").write_text("x = 2\n", encoding="utf-8")
    (loop_root / "helper.py").write_text("written during the task\n", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    report = coordinator_commit(loop_root)

    files = _head_files(loop_root)
    assert "src/ok.py" in files
    assert not files & {"helper.py", "theirs.py"}
    assert report.outside_scope == ["helper.py"]  # theirs.py was there before start: not the task's
    assert "helper.py" in report.detail and "File targets" in report.detail
    assert (loop_root / "helper.py").read_text(encoding="utf-8") == "written during the task\n"


def test_locked_commit_takes_a_row_added_during_the_task(loop_root: Path) -> None:
    _lock(loop_root)
    assert coordinator_start(loop_root, "feature-x").ok
    (loop_root / "helper.py").write_text("y = 1\n", encoding="utf-8")
    plan = loop_root / "docs/specs/feature-x/plan.md"
    plan.write_text(LOCK_PLAN + "| `helper.py` | found while coding |\n", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    report = coordinator_commit(loop_root)

    assert {"helper.py", "docs/specs/feature-x/plan.md"} <= _head_files(loop_root)
    assert report.outside_scope == []


def test_locked_commit_carries_a_generated_file_but_not_one_already_edited(
    loop_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lock(loop_root)
    for name in ("made.md", "edited.md"):
        (loop_root / name).write_text("before\n", encoding="utf-8")
    _git(loop_root, "add", "-A")
    _git(loop_root, "commit", "-m", "maps")
    assert coordinator_start(loop_root, "feature-x").ok
    (loop_root / "edited.md").write_text("someone else's edit\n", encoding="utf-8")

    def refresh(root: Path, _feature: str) -> None:
        for name in ("made.md", "edited.md"):
            (root / name).write_text("regenerated\n", encoding="utf-8")

    monkeypatch.setattr("hive_planner.implementation_loop._refresh_generated_files", refresh)
    _pass_roles_to_reviewer(loop_root)

    report = coordinator_commit(loop_root)  # the only task in its section, so the slice ends here

    files = _head_files(loop_root)
    assert "made.md" in files and "edited.md" not in files
    assert report.outside_scope == ["edited.md"]


def test_locked_commit_never_takes_a_key_file_inside_the_feature(loop_root: Path) -> None:
    _lock(loop_root)
    assert coordinator_start(loop_root, "feature-x").ok
    (loop_root / "config").mkdir()
    (loop_root / "config/.env").write_text("API_KEY=secret\n", encoding="utf-8")
    (loop_root / "config/app.toml").write_text("name = 1\n", encoding="utf-8")
    _pass_roles_to_reviewer(loop_root)

    assert coordinator_commit(loop_root).ok

    files = _head_files(loop_root)
    assert "config/app.toml" in files
    assert "config/.env" not in files


def test_locked_commit_follows_a_feature_file_that_was_moved(loop_root: Path) -> None:
    _lock(loop_root)
    (loop_root / "lib").mkdir()
    _git(loop_root, "mv", "src/ok.py", "lib/ok.py")  # moved before the loop began
    assert coordinator_start(loop_root, "feature-x").ok
    _pass_roles_to_reviewer(loop_root)

    assert coordinator_commit(loop_root).ok

    assert {"src/ok.py", "lib/ok.py"} <= _head_files(loop_root)
    assert _git(loop_root, "ls-files", "src/ok.py", "lib/ok.py").stdout.split() == ["lib/ok.py"]


@pytest.mark.parametrize(
    ("row", "path", "expected"),
    [
        ("tests/test_ok*.py", "tests/test_ok.py", True),
        ("tests/test_ok*.py", "tests/test_ok_more.py", True),
        ("tests/test_ok*.py", "tests/test_other.py", False),
        ("tests/test_ok*.py", "tests/deep/test_ok.py", False),  # one star stays in its folder
        ("src/**/*.py", "src/a/b/c.py", True),
        ("src/**/*.py", "src/c.py", True),
        ("src/**/*.py", "lib/c.py", False),
        ("docs/note?.md", "docs/note1.md", True),
        ("docs/note?.md", "docs/note12.md", False),
        ("app/[id]/page.tsx", "app/[id]/page.tsx", True),  # brackets are plain text, not a set
        ("app/[id]/page.tsx", "app/i/page.tsx", False),
        ("src/*.py", ".hive/x.py", False),
    ],
)
def test_file_target_patterns(row: str, path: str, expected: bool) -> None:
    from hive_planner.implementation_loop import _targets_overlap

    assert _targets_overlap(path, row) is expected
    assert _targets_overlap(row, path) is expected


def test_pattern_rows_overlap_between_two_features() -> None:
    from hive_planner.implementation_loop import _targets_overlap

    assert _targets_overlap("tests/test_pager*.py", "tests/test_*.py")
    assert not _targets_overlap("tests/test_pager*.py", "tests/test_voice*.py")
    assert _targets_overlap("tests/test_pager*.py", "tests/")
    assert not _targets_overlap("tests/test_pager*.py", "src/")
