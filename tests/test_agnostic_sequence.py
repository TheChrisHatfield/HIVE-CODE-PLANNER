"""Step lists: order across rounds, stop and resume, and no overwrite (controls-cards)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hive_planner import agnostic_loop as loop


@pytest.fixture
def root(tmp_path: Path) -> Path:
    loop.install_agnostic_loop(tmp_path)
    return tmp_path


def _run_one(root: Path) -> tuple[str, int]:
    opened, code = loop.begin(root)
    assert code == 0, opened
    _, code = loop.review(root, f"did {opened['step']}")
    return opened["step"], code


def test_steps_run_in_list_order_every_round(root: Path) -> None:
    armed, code = loop.arm_sequence(root, ["Run tests", "Review code"], 2, "src")
    assert (code, armed["total"]) == (0, 4)
    seen = [_run_one(root) for _ in range(4)]
    assert [s for s, _ in seen] == ["Run tests", "Review code"] * 2
    assert [c for _, c in seen] == [0, 0, 0, 2]
    done, code = loop.begin(root)
    assert (code, done["blocked_reason"]) == (2, "sequence complete")


def test_begin_names_the_instruction_place_and_previous_note(root: Path) -> None:
    loop.arm_sequence(root, ["Review code", "Fix findings"], 1, "src")
    _run_one(root)
    opened, _ = loop.begin(root)
    assert opened["step"] == "Fix findings" and opened["where"] == "src"
    assert "previous review note" in opened["rule"]
    assert (root / opened["previous_review"]).is_file()


def test_stop_lets_the_open_step_finish_and_resume_goes_on(root: Path) -> None:
    loop.arm_sequence(root, ["Review code", "Run tests"], 2)
    loop.begin(root)
    loop.stop(root)
    _, code = loop.review(root, "finished the open step")
    assert code == 2
    assert loop.begin(root)[1] == 2
    loop.resume(root)
    assert loop.begin(root)[0]["step"] == "Run tests"


def test_stop_before_the_first_step_begins_nothing(root: Path) -> None:
    loop.arm_sequence(root, ["Review code"], 1)
    loop.stop(root)
    assert loop.begin(root) == ({"ok": False, "action": "begin", "blocked_reason": "stopped"}, 2)


def test_an_unfinished_list_is_not_overwritten(root: Path) -> None:
    loop.arm_sequence(root, ["Review code"], 3)
    assert loop.arm(root, "inspect", 30)[1] == 3
    assert loop.choose(root, {name: 1 for name in loop.rewards(root)}, do_arm=True)[1] == 3
    assert loop.arm_sequence(root, ["Run tests"], 1)[1] == 3
    assert loop.status(root)["sequence"] == ["Review code"]
    assert loop.arm_sequence(root, ["Run tests"], 1, replace=True)[1] == 0


def test_a_single_job_clears_a_stopped_list(root: Path) -> None:
    loop.arm_sequence(root, ["Review code"], 3)
    loop.stop(root)
    assert loop.arm(root, "inspect", 2)[1] == 0
    assert "sequence" not in loop.status(root)


def test_abandon_closes_a_step_no_chat_is_working_on(root: Path) -> None:
    loop.arm_sequence(root, ["Review code"], 2)
    loop.begin(root)
    assert loop.arm_sequence(root, ["Run tests"], 1, replace=True)[1] == 3
    loop.stop(root, abandon=True)
    assert loop.arm_sequence(root, ["Run tests"], 1)[1] == 0


@pytest.mark.parametrize("steps,rounds", [([], 1), (["Review code"] * 2, 1), (["Review code"], 0),
                                          (["Review code"], 21), (["nope"], 1)])
def test_bad_lists_are_refused(root: Path, steps: list[str], rounds: int) -> None:
    assert loop.arm_sequence(root, steps, rounds)[1] == 3


def test_own_steps_are_kept_beside_the_built_ins(root: Path) -> None:
    assert loop.add_own_step(root, "Check UI", "Open each screen and note problems.") is None
    assert loop.add_own_step(root, "Check UI", "again")
    assert loop.add_own_step(root, "a,b", "commas split the command line")
    assert loop.add_own_step(root, "Review code", "built-in name")
    assert loop.step_names(root) == [*loop.BUILTIN_STEPS, "Check UI"]
    loop.arm_sequence(root, ["Check UI"], 1)
    assert loop.begin(root)[0]["rule"].startswith("Open each screen")
    assert loop.remove_own_step(root, "Check UI") and not loop.remove_own_step(root, "inspect")
    catalog = json.loads((root / loop.LOOP_DIR / loop.CATALOG_NAME).read_text(encoding="utf-8"))
    assert "inspect" in catalog["rewards"] and "Check UI" not in catalog["rewards"]


def test_the_installed_script_runs_a_list(root: Path) -> None:
    import subprocess
    import sys

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "scripts/agnostic_loop.py", *args], cwd=root,
                              capture_output=True, text=True, timeout=60)

    assert run("arm", "--steps", "Review code,Run tests", "--rounds", "2").returncode == 0
    assert json.loads(run("begin").stdout)["step"] == "Review code"
    assert run("stop").returncode == 0
    assert run("review", "--note", "ok").returncode == 2
    assert run("resume").returncode == 0
    assert json.loads(run("begin").stdout)["step"] == "Run tests"


def test_a_step_in_an_unfinished_list_cannot_be_deleted_and_bad_counts_do_not_crash(tmp_path) -> None:
    import json

    loop.install_agnostic_loop(tmp_path)
    assert loop.add_own_step(tmp_path, "Docs", "Write the docs") is None
    loop.arm_sequence(tmp_path, ["Docs"], 1)

    assert loop.step_in_use(tmp_path, "Docs")
    loop.begin(tmp_path)
    loop.review(tmp_path, "done")
    assert not loop.step_in_use(tmp_path, "Docs")

    state = tmp_path / loop.LOOP_DIR / "state.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "rounds": "two"}))
    assert loop.begin(tmp_path)[1] in (0, 2)
