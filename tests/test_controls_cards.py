"""The Controls panel logic (controls-cards)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hive_planner import agnostic_loop, bug_hunt
from hive_planner import implementation_loop as coding
from hive_planner.launcher import controls_cards as cards


def test_a_project_starts_with_the_two_examples(tmp_path: Path) -> None:
    assert list(cards.load_saved(tmp_path)) == ["Code review", "Bug sweep"]
    assert not (tmp_path / cards.SAVED_PATH).exists()  # reading writes nothing


def test_save_and_delete_keep_the_others(tmp_path: Path) -> None:
    assert cards.save_combination(tmp_path, "  Mine  ", {"mode": "bugs", "fixes": 10}) is None
    assert cards.load_saved(tmp_path)["Mine"] == {"mode": "bugs", "fixes": 10}
    cards.delete_saved(tmp_path, "Bug sweep")
    assert list(cards.load_saved(tmp_path)) == ["Code review", "Mine"]


def test_saved_combinations_are_limited(tmp_path: Path) -> None:
    for number in range(cards.MAX_SAVED - 2):
        assert cards.save_combination(tmp_path, f"n{number}", {}) is None
    assert cards.save_combination(tmp_path, "one too many", {})
    assert cards.save_combination(tmp_path, "n0", {"mode": "bugs"}) is None  # replacing is fine
    assert cards.save_combination(tmp_path, "", {})


@pytest.fixture
def project(tmp_path: Path) -> Path:
    for mode in cards.MODES:
        assert cards.set_up(tmp_path, mode) == ""
    return tmp_path


def _panel(*steps: str, **kwargs) -> cards.Panel:
    return cards.Panel(steps=list(steps), **kwargs)


def test_press_order_is_run_order_and_a_second_press_lifts() -> None:
    panel = cards.Panel()
    for name in ("Run tests", "Review code", "Run tests", "Run tests"):
        panel.toggle(name)
    assert panel.steps == ["Review code", "Run tests"]
    assert panel.sentence("Planner") == "Review code → Run tests, 3 times, on whole project, in Planner."
    assert cards.Panel().sentence() == "Add at least one step."


def test_a_saved_combination_presses_the_same_buttons() -> None:
    panel = _panel("Review code", rounds=5, where="Changed files")
    other = cards.Panel(mode="bugs")
    other.apply(panel.combination())
    assert (other.mode, other.steps, other.rounds, other.where) == ("steps", ["Review code"], 5, "Changed files")
    other.apply({"mode": "nope", "rounds": "7", "steps": 3, "fixes": True, "junk": 1})
    assert (other.mode, other.rounds, other.steps, other.fixes) == ("steps", 5, ["Review code"], 50)


def test_run_prepares_the_list_and_a_second_press_reuses_it(project: Path) -> None:
    panel = _panel("Review code", "Run tests", rounds=2)
    first = cards.prepare_or_ask(project, panel, set())
    assert first.ok and "do not arm" in first.note
    assert cards.prepare_or_ask(project, panel, set()).ok
    assert agnostic_loop.peek_state(project)["sequence"] == ["Review code", "Run tests"]


def test_another_list_is_not_replaced_without_a_yes(project: Path) -> None:
    cards.prepare_or_ask(project, _panel("Review code"), set())
    asked = cards.prepare_or_ask(project, _panel("Run tests"), set())
    assert not asked.ok and asked.ask.key == "replace_list"
    assert cards.prepare_or_ask(project, _panel("Run tests"), {"replace_list"}).ok


def test_an_open_step_is_dropped_only_with_a_yes(project: Path) -> None:
    panel = _panel("Review code")
    cards.prepare_or_ask(project, panel, set())
    agnostic_loop.begin(project)
    assert cards.prepare_or_ask(project, panel, set()).ask.key == "abandon_step"
    assert cards.prepare_or_ask(project, panel, {"abandon_step"}).ok
    assert agnostic_loop.peek_state(project)["status"] == "paused"


def test_stop_offers_continue_until_a_button_changes(project: Path) -> None:
    panel = _panel("Review code", "Run tests", rounds=2)
    cards.prepare_or_ask(project, panel, set())
    agnostic_loop.begin(project)
    agnostic_loop.review(project, "one")
    agnostic_loop.stop(project)
    assert cards.status(project, panel).text == "Stopped after 1 of 4 passes."
    assert cards.can_continue(project, panel)
    assert not cards.can_continue(project, _panel("Run tests", "Review code", rounds=2))
    assert cards.prepare_or_ask(project, panel, set()).ok
    assert cards.status(project, panel).text == "Round 1 of 2: Run tests."


def test_start_over_goes_back_to_the_first_step(project: Path) -> None:
    panel = _panel("Review code", "Run tests")
    cards.prepare_or_ask(project, panel, set())
    agnostic_loop.begin(project)
    agnostic_loop.review(project, "one")
    agnostic_loop.stop(project)
    cards.start_over(project)
    assert agnostic_loop.peek_state(project)["position"] == 0


def test_a_project_without_a_loop_is_told_so(tmp_path: Path) -> None:
    result = cards.prepare_or_ask(tmp_path, _panel("Review code"), set())
    assert not result.ok and "not set up" in result.error


def test_the_fix_limit_is_written_only_when_it_changes(project: Path) -> None:
    assert cards.prepare_or_ask(project, cards.Panel(mode="bugs", fixes=25), set()).ok
    assert bug_hunt.installed_run_settings(project)["iterations"] == 25


def test_a_refusal_with_an_override_becomes_a_question(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a, **kwargs):
        if not kwargs["allow_dirty"]:
            raise coding.CoordinatorError("unrelated changes — pass --allow-dirty")
        raise coding.CoordinatorError("not ready")

    monkeypatch.setattr(coding, "coordinator_start", refuse)
    panel = cards.Panel(mode="spec", feature="f")
    assert cards.prepare_or_ask(project, panel, set()).ask.key == "allow_dirty"
    second = cards.prepare_or_ask(project, panel, {"allow_dirty"})
    assert second.ask is None and second.error == "not ready"


def test_commit_says_when_it_will_push(project: Path) -> None:
    import subprocess

    commands = project / coding.LOOP_DIR / "commands.json"
    commands.parent.mkdir(parents=True, exist_ok=True)
    commands.write_text('{"push": true}', encoding="utf-8")
    assert "pushes" not in cards.commit_question(project).text  # no origin: nothing leaves

    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "remote", "add", "origin", "https://example.invalid/x.git"],
                   check=True)
    for value in ("true", '"true"', "1"):  # everything the commit treats as on
        commands.write_text(f'{{"push": {value}}}', encoding="utf-8")
        assert "pushes" in cards.commit_question(project).text, value
    commands.write_text('{"push": false}', encoding="utf-8")
    assert "pushes" not in cards.commit_question(project).text


def test_run_again_does_not_restart_a_running_spec(tmp_path: Path, monkeypatch) -> None:
    cards.set_up(tmp_path, "spec")
    state = SimpleNamespace(feature="demo", status="running")
    monkeypatch.setattr(cards.coding, "_load_state", lambda root: state)
    monkeypatch.setattr(cards.coding, "coordinator_start", lambda *a, **k: pytest.fail("started again"))
    monkeypatch.setattr(cards, "_loop_in_progress", lambda root, phrase: False)

    ready = cards.prepare(tmp_path, cards.Panel(mode="spec", feature="demo"), set())

    assert ready.ok and "do not run start again" in ready.note
    assert "No stop hook will ping this chat" in ready.note  # Set up installs none
    assert not set(ready.line) & set('"&|<>^%\r\n') and "without waiting for a stop hook" in ready.line

    hook = tmp_path / cards.SPEC_HOOK
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("", encoding="utf-8")
    assert "stop hook" not in cards.prepare(tmp_path, cards.Panel(mode="spec", feature="demo"), set()).note
    by_hand = cards.prepare(tmp_path, cards.Panel(mode="spec", feature="demo"), {cards.NO_HOOK})
    assert "No stop hook will ping this chat" in by_hand.note  # that hook runs in Cursor only


def test_a_blocked_spec_is_not_called_busy_and_says_why(tmp_path: Path, monkeypatch) -> None:
    cards.set_up(tmp_path, "spec")
    state = SimpleNamespace(feature="demo", status="blocked")
    monkeypatch.setattr(cards.coding, "_load_state", lambda root: state)
    refusal = "loop is blocked \u2014 pass --force-feature after the human agrees. Why: the spec is missing it"
    monkeypatch.setattr(cards.coding, "coordinator_start",
                        lambda *a, **k: SimpleNamespace(to_dict=lambda: {"ok": False, "blocked_reason": refusal}))
    monkeypatch.setattr(cards, "_loop_in_progress", lambda root, phrase: True)

    ask = cards.prepare_or_ask(tmp_path, cards.Panel(mode="spec", feature="demo"), set()).ask

    assert ask.key == "force_feature" and ask.text == "It stopped because: the spec is missing it"
    switching = "loop is running for 'a' \u2014 pass --force-feature to switch"
    assert cards._in_panel_words(switching) == "loop is running for 'a'"


def test_a_blocked_spec_says_it_stopped_and_offers_no_step(tmp_path: Path) -> None:
    cards.set_up(tmp_path, "spec")
    path = tmp_path / coding.LOOP_DIR / "state.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(feature="demo", status="blocked", blocked_reason="the spec does not cover this")
    path.write_text(json.dumps(data), encoding="utf-8")

    state = cards.status(tmp_path, cards.Panel(mode="spec", feature="demo"))

    assert "Stopped: the spec does not cover this" in state.text
    assert state.next_step == "" and not state.running


def test_a_finished_feature_sends_nothing(tmp_path: Path, monkeypatch) -> None:
    cards.set_up(tmp_path, "spec")
    report = {"ok": True, "blocked_reason": "complete", "next_role": ""}
    monkeypatch.setattr(cards.coding, "coordinator_start",
                        lambda *a, **k: SimpleNamespace(to_dict=lambda: dict(report)))
    panel = cards.Panel(mode="spec", feature="demo")

    done = cards.prepare(tmp_path, panel, set())
    assert not done.ok and "Every task of demo is done" in done.error

    report["next_role"] = "retrospective"  # that one still has work for a chat
    ready = cards.prepare(tmp_path, panel, set())
    assert ready.ok and "retrospective" in ready.note and "handoff`" not in ready.note


def test_dropping_an_open_step_closes_it_even_when_the_list_resumes(tmp_path: Path) -> None:
    cards.set_up(tmp_path, "steps")
    panel = cards.Panel(steps=["Run tests"], rounds=3)
    assert cards.prepare(tmp_path, panel, set()).ok
    cards.agnostic_loop.begin(tmp_path)
    cards.agnostic_loop.stop(tmp_path)

    assert cards.prepare(tmp_path, panel, set()).ask.key == "abandon_step"
    assert cards.prepare(tmp_path, panel, {"abandon_step"}).ok
    assert cards.agnostic_loop.peek_state(tmp_path).get("status") != "running"


def test_a_second_press_after_a_pass_was_reported_asks_first(project: Path) -> None:
    panel = _panel("Run tests", "Review code", rounds=2)
    assert cards.prepare(project, panel, set()).ok
    cards.agnostic_loop.begin(project)
    cards.agnostic_loop.review(project, "ran them")

    asked = cards.prepare(project, panel, set())

    assert asked.ask is not None and asked.ask.key == "send_anyway"
    assert cards.prepare(project, panel, {"send_anyway"}).ok


def test_a_refused_start_puts_the_team_back(tmp_path: Path, monkeypatch) -> None:
    cards.set_up(tmp_path, "spec")

    def refuse(*args, **kwargs):
        raise cards.coding.CoordinatorError("dirty tree; pass --allow-dirty")

    monkeypatch.setattr(cards.coding, "coordinator_start", refuse)
    panel = cards.Panel(mode="spec", feature="demo", team="4-pack")

    asked = cards.prepare_or_ask(tmp_path, panel, {"change_team"})

    assert asked.ask is not None and asked.ask.key == "allow_dirty"
    assert cards.coding.read_installed_pack(tmp_path) == "1-pack"


def test_run_leaves_edited_loop_files_alone_and_refreshes_an_old_copy(project: Path) -> None:
    script = project / cards.agnostic_loop.KIT_SCRIPT
    edited = script.read_text(encoding="utf-8") + "\n# my edit\n"
    script.write_text(edited, encoding="utf-8")

    assert cards.prepare(project, _panel("Run tests"), set()).ok
    assert script.read_text(encoding="utf-8") == edited

    script.write_text("# from before step lists\n", encoding="utf-8")
    assert cards.prepare(project, _panel("Run tests"), set()).ok
    assert "def arm_sequence(" in script.read_text(encoding="utf-8")


def test_the_title_says_next_until_a_step_is_open(project: Path) -> None:
    panel = _panel("Run tests", rounds=2)
    assert cards.prepare(project, panel, set()).ok

    assert cards.status(project, panel).text == "Next: round 1 of 2: Run tests."
    cards.agnostic_loop.begin(project)
    assert cards.status(project, panel).text == "Round 1 of 2: Run tests."


def test_a_damaged_saved_file_is_not_written_over(tmp_path: Path) -> None:
    path = tmp_path / cards.SAVED_PATH
    path.parent.mkdir(parents=True)
    path.write_text('{"Mine": {"mode": "bugs"},}', encoding="utf-8")

    assert "cannot be read" in cards.save_combination(tmp_path, "New", {"mode": "bugs"})
    cards.delete_saved(tmp_path, "Bug sweep")

    assert path.read_text(encoding="utf-8") == '{"Mine": {"mode": "bugs"},}'


def test_a_saved_entry_cannot_leave_the_project_or_name_an_unknown_team(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    for where in ("..", "../..", str(tmp_path), "gone"):
        assert cards.folder_gone(project, cards.Panel(where=where)), where
    for where in ("src", "Whole project", "Changed files"):
        assert not cards.folder_gone(project, cards.Panel(where=where)), where

    panel = cards.Panel()
    panel.apply({"team": "9-pack"})
    assert panel.team == "1-pack"
