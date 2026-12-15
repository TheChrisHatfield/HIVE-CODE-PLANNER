"""The Controls loop blocks: what is on screen, and what Run sends (controls-cards)."""

from __future__ import annotations

import subprocess
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

from hive_planner import agnostic_loop, bug_hunt_light
from hive_planner.launcher import app as appmod
from hive_planner.launcher import controls_cards as cards
from hive_planner.launcher import controls_deck
from hive_planner.launcher.claude_chat_delivery import page_body
from hive_planner.launcher.theme import apply_ttk_style


@pytest.fixture
def deck(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(controls_deck.ide_windows, "open_windows", list)  # not this computer's
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    apply_ttk_style(root)
    project = tmp_path / "proj"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    assert cards.set_up(project, "steps") == ""

    app = appmod.HivePlannerApp.__new__(appmod.HivePlannerApp)
    app.root = root
    app.config = type("Config", (), {"active_project": str(project)})()
    app._run_bg = lambda work, done: done(work())
    made = controls_deck.ControlsDeck(app, root)
    made.test_project = project
    yield made
    root.destroy()


def steps(deck):
    """The open agnostic block a new panel starts with."""
    return deck.blocks[0]


def pick(block, key: str, value: str) -> None:
    """Choose `value` in the drop-down `key`, as a person would."""
    box = block.w[key]
    assert value in box.cget("values"), (key, value, box.cget("values"))
    box.var.set(value)
    box.event_generate("<<ComboboxSelected>>")


def add(block, *names: str) -> None:
    for name in names:
        pick(block, "add", name)


def buttons(block) -> list[str]:
    return [button.cget("text") for button in block.run_buttons]


def press(block, label: str) -> None:
    next(b for b in block.run_buttons if b.cget("text").endswith(label)).invoke()


def ready_chat(deck, name: str = "agent:builder") -> None:
    deck.pick_chat(name, name.rsplit(":")[-1])  # a colon: no chat hooks to offer


def sender(monkeypatch, sent: list, outcome: str = "sent") -> None:
    monkeypatch.setattr(controls_deck, "execute_controls",
                        lambda loop, name, repo, adapter: sent.append((loop, name, adapter.note)) or outcome)


def test_a_new_panel_has_an_open_agnostic_block_and_a_folded_code_spec_block(deck) -> None:
    first, second = deck.blocks
    assert (first.panel.mode, first.folded, second.panel.mode, second.folded) == ("steps", False, "spec", True)
    assert first.kind_var.get() == "Agnostic loop" and second.kind_var.get() == "Code Spec"
    assert first.body.winfo_manager() and not second.body.winfo_manager()
    assert buttons(second) == ["▶ Run"]


def test_steps_are_numbered_and_can_be_moved_and_removed(deck) -> None:
    block = steps(deck)
    add(block, "Run tests", "Review code", "Fix findings")
    assert block.panel.steps == ["Run tests", "Review code", "Fix findings"]
    assert "Run tests" not in block.w["add"].cget("values"), "a step is in the list once"
    assert str(block.w["up0"].cget("state")) == "disabled" and str(block.w["down2"].cget("state")) == "disabled"

    block.w["up2"].invoke()
    block.w["down0"].invoke()
    assert block.panel.steps == ["Fix findings", "Run tests", "Review code"]
    block.w["drop1"].invoke()
    assert block.panel.steps == ["Fix findings", "Review code"]
    assert "drop2" not in block.w


def test_each_loop_shows_only_its_own_settings(deck) -> None:
    block = steps(deck)
    assert {"add", "where", "times", "saved"} <= set(block.w) and "feature" not in block.w
    cards.set_up(deck.test_project, "spec")
    pick_kind(block, "Code Spec")
    assert {"feature", "team", "saved"} <= set(block.w) and "add" not in block.w
    cards.set_up(deck.test_project, "bugs")
    pick_kind(block, "Bug hunt")
    assert "fixes" in block.w and "feature" not in block.w


def pick_kind(block, label: str) -> None:
    block.kind_var.set(label)
    block.kind_box.event_generate("<<ComboboxSelected>>")


def test_blocks_are_added_folded_and_removed_but_never_the_last(deck) -> None:
    deck.add_button.invoke()
    assert [b.panel.mode for b in deck.blocks] == ["steps", "spec", "steps"]
    extra = deck.blocks[2]
    extra.fold_button.invoke()
    assert extra.folded and not extra.body.winfo_manager() and buttons(extra) == ["▶ Run"]
    for block in list(deck.blocks[1:]):
        block.remove_button.invoke()
    assert len(deck.blocks) == 1
    assert str(deck.blocks[0].remove_button.cget("state")) == "disabled"


def test_two_agnostic_blocks_keep_their_own_settings_and_only_one_shows_the_run(deck, monkeypatch) -> None:
    sent: list = []
    sender(monkeypatch, sent)
    first = steps(deck)
    second = deck.add_block()
    add(first, "Run tests")
    add(second, "Review code")
    pick(second, "times", "1")
    ready_chat(deck)
    second.run()

    assert agnostic_loop.peek_state(deck.test_project)["sequence"] == ["Review code"]
    assert "Review code" in second.run_title.cget("text") and first.run_title.cget("text") == "Ready"
    assert "■ Stop after this step" in buttons(second) and buttons(first) == ["▶ Run"]
    assert second.message.get().startswith("sent") and first.message.get() == ""


def test_the_block_that_can_stop_a_running_list_is_not_removed(deck, monkeypatch) -> None:
    sender(monkeypatch, [])
    block = steps(deck)
    add(block, "Run tests")
    ready_chat(deck)
    block.run()
    block.remove_button.invoke()

    assert block in deck.blocks and "Stop it" in block.message.get()


def test_run_waits_for_a_step_and_a_chat(deck) -> None:
    block = steps(deck)

    def run() -> str:
        return str(block.run_buttons[0].cget("state"))

    assert run() == "disabled"
    add(block, "Run tests")
    assert run() == "normal"
    press(block, "Run")  # no chat: it says what to do and sends nothing
    assert block.message.get() == controls_deck.NEEDS_CHAT
    assert deck.message.get() == controls_deck.NEEDS_CHAT, "said beside the list it scrolls to"
    assert not agnostic_loop.peek_state(deck.test_project).get("sequence")
    deck._targets = {"Planner chat": "session-1"}
    deck.chat_var.set("Planner chat")
    deck.chat_box.event_generate("<<ComboboxSelected>>")

    assert run() == "normal" and block.message.get() == ""
    assert block.sentence.cget("text").endswith("in Planner chat.")


def one_window(monkeypatch, deck, *keys: str) -> None:
    from hive_planner.launcher.ide_windows import IdeWindow

    title = f"main.py - {deck.test_project.name} - Editor"
    monkeypatch.setattr(controls_deck.ide_windows, "open_windows", lambda: [IdeWindow(k, title) for k in keys])


@pytest.mark.parametrize("chats, keys, picked", [
    (["a"], [], "a"),
    (["a"], ["cursor"], "a"),
    (["a", "b"], ["cursor"], ""),
    ([], ["cursor"], "ide:paste:cursor"),
    ([], ["cursor", "vscode"], ""),
])
def test_only_a_single_candidate_is_picked(deck, monkeypatch, chats, keys, picked) -> None:
    rows = [{"session": c, "title": c, "name": c, "id": c} for c in chats]
    monkeypatch.setattr(controls_deck.pager_onboard, "open_chats", lambda root, sessions_dir=None: rows)
    one_window(monkeypatch, deck, *keys)
    deck.look_again()

    assert deck.chat == picked
    assert bool(deck.message.get()) == bool(picked)
    if picked:
        assert deck.chat_var.get() in deck.chat_box.cget("values")


def test_run_prepares_the_loop_and_sends_it_with_what_was_set(deck, monkeypatch) -> None:
    sent: list = []
    sender(monkeypatch, sent)
    block = steps(deck)
    add(block, "Run tests")
    pick(block, "times", "5")
    ready_chat(deck)
    press(block, "Run")

    assert [(loop, name) for loop, name, _note in sent] == [("Agnostic loop", "agent:builder")]
    assert sent[0][2], "the chat is told what is already set up"
    state = agnostic_loop.peek_state(deck.test_project)
    assert state["sequence"] == ["Run tests"] and state["rounds"] == 5
    assert block.message.get().startswith("sent")


def test_a_note_is_added_to_the_page_only_when_there_is_one(tmp_path: Path) -> None:
    plain = page_body("agnostic loop", tmp_path)

    assert page_body("agnostic loop", tmp_path, "") == plain
    assert page_body("agnostic loop", tmp_path, "Already armed.") == plain + "\nAlready armed."


def test_look_again_detects_afresh_unless_a_person_picked(deck, monkeypatch) -> None:
    rows: list = []
    monkeypatch.setattr(controls_deck.pager_onboard, "open_chats", lambda root, sessions_dir=None: rows)
    one_window(monkeypatch, deck, "cursor")
    deck.look_again()
    assert deck.chat == "ide:paste:cursor"

    rows.append({"session": "a", "title": "a", "name": "a", "id": "a"})
    deck.look_again()
    assert deck.chat == "a", "a chat that opened is preferred to the window"

    deck.pick_chat("ide:paste:cursor", "Cursor: open window (paste)")
    deck.look_again()
    assert deck.chat == "ide:paste:cursor"
    assert deck.chat_var.get() in deck.chat_box.cget("values")


def test_a_picked_chat_that_closed_is_no_longer_a_guess(deck, monkeypatch) -> None:
    rows = [{"session": "a", "title": "a", "name": "a", "id": "a"}]
    monkeypatch.setattr(controls_deck.pager_onboard, "open_chats", lambda root, sessions_dir=None: rows)
    deck.look_again()
    rows.clear()
    deck.refresh_chats()

    assert deck.chat == "" and not deck.guessed


def test_without_a_project_there_are_no_blocks(deck) -> None:
    deck.app.config.active_project = ""
    deck.sync()

    assert deck.blocks == [] and "Link a project" in deck.project.cget("text")
    assert not deck.chat_card.winfo_manager() and not deck.foot.winfo_manager()
    deck.app.config.active_project = str(deck.test_project)
    deck.sync()
    assert len(deck.blocks) == 2 and deck.chat_card.winfo_manager()


def test_show_mode_opens_the_block_for_that_loop_or_adds_one(deck) -> None:
    deck.show_mode("spec")
    assert len(deck.blocks) == 2 and not deck.blocks[1].folded
    deck.show_mode("bugs")
    assert [b.panel.mode for b in deck.blocks] == ["steps", "spec", "bugs"]


def test_ides_are_looked_for_only_when_the_list_opens_and_a_failed_look_keeps_copy(deck, monkeypatch) -> None:
    looked: list[Path] = []

    def broken(repo, opener=None):
        looked.append(repo)
        raise OSError("denied")

    monkeypatch.setattr(controls_deck.ide_targets, "chat_entries", broken)
    deck.refresh_chats()
    assert looked == []

    deck.refresh_chats(ides=True)

    assert looked and controls_deck.ide_targets.COPY_LABEL in deck.chat_box.cget("values")


def test_the_line_naming_the_ide_window_is_kept(deck, monkeypatch) -> None:
    def copied(loop, name, repo, adapter):
        adapter.reason, adapter.clipboard = "The Rider window on this project was brought forward.", "code spec"
        return "copied"

    monkeypatch.setattr(controls_deck, "execute_controls", copied)
    deck.app._copy_execute_phrase = lambda phrase: "Paste it."
    block = steps(deck)
    add(block, "Run tests")
    ready_chat(deck, f"{controls_deck.ide_targets.PASTE_PREFIX}rider")
    block.run()

    assert "Rider window" in block.message.get() and block.message.get().endswith("Paste it.")


def test_a_result_for_a_project_that_was_left_is_dropped(deck) -> None:
    seen: list[dict] = []
    waiting: list = []
    deck.app._run_bg = lambda work, done: waiting.append((work, done))
    deck.background(lambda: {"outcome": "sent"}, seen.append)
    assert deck.busy and str(deck.add_button.cget("state")) == "disabled"

    deck.app.config.active_project = str(deck.test_project.parent)
    work, done = waiting[0]
    done(work())

    assert seen == [] and not deck.busy


def test_the_message_goes_to_the_chat_picked_when_run_was_pressed(deck, monkeypatch) -> None:
    sent: list = []
    sender(monkeypatch, sent)
    waiting: list = []
    block = steps(deck)
    add(block, "Run tests")
    ready_chat(deck, "agent:first")
    deck.app._run_bg = lambda work, done: waiting.append((work, done))
    block.run()
    deck.chat, deck.chat_label = "agent:second", "second"  # picked while still getting ready
    while waiting:
        work, done = waiting.pop(0)
        done(work())

    assert [name for _loop, name, _note in sent] == ["agent:first"]


def test_a_saved_feature_that_is_gone_is_said_and_not_kept(deck) -> None:
    cards.save_combination(deck.test_project, "Old build", {"mode": "spec", "feature": "removed", "team": "1-pack"})
    deck.draw()
    block = steps(deck)
    pick(block, "saved", "Old build")

    assert block.panel.mode == "spec" and block.panel.feature == ""
    assert "removed" in block.message.get()


def test_the_step_limit_is_said(deck) -> None:
    block = steps(deck)
    block.panel.steps = [f"step {n}" for n in range(agnostic_loop.MAX_STEPS)]
    block.add_step("Run tests")

    assert "Run tests" not in block.panel.steps
    assert str(agnostic_loop.MAX_STEPS) in block.message.get()


def test_a_chat_in_another_editor_is_told_what_is_already_set_up(deck, monkeypatch) -> None:
    sent: list[str] = []

    def keep(loop, name, repo, adapter):
        outcome = adapter.deliver(name, repo, "agnostic loop")
        sent.append(adapter.clipboard)
        return outcome

    monkeypatch.setattr(controls_deck, "execute_controls", keep)
    deck.app._offer_execute_hooks = lambda inst, root: True
    deck.app._copy_execute_phrase = lambda text: "Copied."
    block = steps(deck)
    add(block, "Run tests")
    ready_chat(deck, controls_deck.ide_targets.COPY_ID)
    block.run()

    assert sent and sent[0].endswith("The steps are already set up, so do not arm or choose, and run every step in the list")
    assert not set(sent[0]) & set('"&|<>^%\r\n')


def test_a_damaged_saved_file_is_said_until_it_is_fixed(deck) -> None:
    path = deck.test_project / cards.SAVED_PATH
    path.write_text("{bad", encoding="utf-8")
    block = steps(deck)

    def said() -> list:
        return [w.cget("text") for w in block.body.winfo_children()
                if isinstance(w, tk.Label) and "cannot be read" in w.cget("text")]
    deck.draw()
    assert said()
    path.unlink()
    deck.draw()
    assert not said()


def test_an_own_step_in_an_unfinished_list_is_not_deleted(deck, monkeypatch) -> None:
    agnostic_loop.add_own_step(deck.test_project, "Docs", "write")
    agnostic_loop.arm_sequence(deck.test_project, ["Docs"], 1)
    monkeypatch.setattr(controls_deck.dialogs, "ask", lambda *a, **k: pytest.fail("asked to delete"))
    deck.draw()
    block = steps(deck)
    pick(block, "delete_own", "Docs")

    assert "Docs" in agnostic_loop.step_names(deck.test_project)
    assert "has not finished" in block.message.get()


def test_a_deleted_own_step_leaves_every_block(deck, monkeypatch) -> None:
    agnostic_loop.add_own_step(deck.test_project, "Docs", "write")
    monkeypatch.setattr(controls_deck.dialogs, "ask", lambda *a, **k: True)
    deck.draw()
    first, second = steps(deck), deck.add_block()
    add(first, "Docs")
    add(second, "Docs")
    pick(first, "delete_own", "Docs")

    assert first.panel.steps == [] == second.panel.steps
    assert "delete_own" not in first.w, "nothing of yours left to delete"


def test_start_over_with_a_step_open_asks_and_then_goes_back(deck, monkeypatch) -> None:
    agnostic_loop.arm_sequence(deck.test_project, ["Run tests", "Review code"], 1)
    agnostic_loop.begin(deck.test_project)
    agnostic_loop.stop(deck.test_project)
    answers = [False, True]
    monkeypatch.setattr(controls_deck.dialogs, "ask", lambda *a, **k: answers.pop(0))
    block = steps(deck)
    add(block, "Run tests", "Review code")
    pick(block, "times", "1")

    assert "still open" in block.run_title.cget("text")
    press(block, "Start over")  # no
    assert agnostic_loop.peek_state(deck.test_project)["status"] == "running"
    press(block, "Start over")  # yes
    state = agnostic_loop.peek_state(deck.test_project)
    assert (state["position"], state["stopped"], state["status"]) == (0, False, "paused")


def test_a_refused_name_keeps_the_dialog_and_what_was_typed(deck, monkeypatch) -> None:
    seen: list = []
    deck.app._dialog = lambda: tk.Toplevel(deck.app.root)

    def type_and_save(dialog) -> None:
        def walk(widget):
            for child in widget.winfo_children():
                yield child
                yield from walk(child)

        name, text = [w for w in walk(dialog) if isinstance(w, tk.Entry) and not isinstance(w, ttk.Entry)]
        save = next(w for w in walk(dialog) if isinstance(w, ttk.Button) and w.cget("text") == "Save")
        name.insert(0, "run TESTS")
        text.insert(0, "a long instruction")
        save.invoke()
        seen.append((dialog.winfo_exists(), text.get(),
                     [w.cget("text") for w in walk(dialog) if isinstance(w, tk.Label)]))
        name.delete(0, "end")
        name.insert(0, "My check")
        save.invoke()

    monkeypatch.setattr(controls_deck.dialogs, "_show", lambda app, dialog, focus: type_and_save(dialog))
    block = steps(deck)
    pick(block, "add", controls_deck.OWN_STEP)

    assert seen[0][0] and seen[0][1] == "a long instruction"
    assert any("already a step named Run tests" in label for label in seen[0][2])
    assert block.panel.steps == ["My check"]


def test_a_damaged_step_list_is_said_and_a_copy_is_kept(tmp_path):
    cards.set_up(tmp_path, "steps")
    catalog = tmp_path / agnostic_loop.LOOP_DIR / agnostic_loop.CATALOG_NAME
    catalog.write_text("{bad", encoding="utf-8")
    said = cards.status(tmp_path, cards.Panel(steps=["Run tests"])).text
    assert "hidden until this is fixed" in said and "catalog.json" in said
    agnostic_loop.install_agnostic_loop(tmp_path)
    assert catalog.with_name("catalog.json.damaged").read_text(encoding="utf-8") == "{bad"
    assert cards.status(tmp_path, cards.Panel(steps=["Run tests"])).text == cards.Status().text


def test_saving_nothing_replacing_a_name_and_a_folder_that_is_gone(deck, monkeypatch):
    asked = []
    monkeypatch.setattr(controls_deck.dialogs, "ask_name", lambda *a, **k: asked.append(k["keep"]) or None)
    block = steps(deck)
    block.w["save"].invoke()
    assert not asked and block.message.get() == "Add at least one step."

    add(block, "Run tests")
    block.w["save"].invoke()
    keep, root = asked[0], deck.root_path()
    assert "Press Save again" in keep("Code review", "")
    assert cards.load_saved(root)["Code review"]["steps"] != ["Run tests"]
    assert keep("Code review", "") is None
    assert cards.load_saved(root)["Code review"]["steps"] == ["Run tests"]

    cards.save_combination(root, "Old", {"mode": "steps", "steps": ["Run tests"], "where": "gone_dir", "rounds": 1})
    deck.draw()
    pick(block, "saved", "Old")
    assert block.panel.where == "Whole project" and "no longer exists" in block.message.get()
    block.panel.where = "gone_dir"
    assert "no longer exists" in cards.prepare(root, block.panel, set()).error


def test_a_saved_one_can_be_deleted(deck, monkeypatch) -> None:
    monkeypatch.setattr(controls_deck.dialogs, "ask", lambda *a, **k: True)
    block = steps(deck)
    assert str(block.w["delete"].cget("state")) == "disabled"
    pick(block, "saved", "Code review")
    block.w["delete"].invoke()

    assert "Code review" not in cards.load_saved(deck.test_project)


def test_stop_says_what_really_happens(deck):
    block = steps(deck)
    agnostic_loop.arm_sequence(deck.root_path(), ["Run tests"], 1, "")
    block.stop()
    assert block.message.get() == "Stopped. No step was open, and none starts."


def test_look_again_says_the_picked_chat_has_closed(deck):
    deck.pick_chat("gone-session", "Old chat")
    deck.look_button.invoke()

    assert deck.chat == "" and deck.chat_var.get() == ""
    assert "has closed" in deck.message.get()
    assert "Old chat" not in steps(deck).sentence.cget("text")


def test_saying_no_to_the_second_question_keeps_the_open_step(tmp_path):
    cards.set_up(tmp_path, "steps")
    panel = cards.Panel(steps=["Run tests"], rounds=1)
    assert cards.prepare_or_ask(tmp_path, panel, set()).ok
    agnostic_loop.begin(tmp_path)
    panel.steps = ["Review code"]
    second = cards.prepare_or_ask(tmp_path, panel, {"abandon_step"})
    assert second.ask.key == "replace_list"
    state = agnostic_loop.peek_state(tmp_path)
    assert state["status"] == "running" and not state.get("stopped")
    assert cards.prepare_or_ask(tmp_path, panel, {"abandon_step", "replace_list"}).ok
    state = agnostic_loop.peek_state(tmp_path)
    assert state["sequence"] == ["Review code"] and state["status"] == "paused" and not state.get("stopped")


def test_the_remaining_controls_reach_what_they_name(deck, monkeypatch) -> None:
    from hive_planner.launcher import service

    project = deck.test_project
    block = steps(deck)
    (project / "src").mkdir()
    monkeypatch.setattr(controls_deck.filedialog, "askdirectory", lambda **k: str(project / "src"))
    pick(block, "where", controls_deck.CHOOSE_FOLDER)
    assert block.panel.where == "src" and block.w["where"].var.get() == "src"

    pick_kind(block, "Bug hunt")
    assert "not set up" in str([w.cget("text") for row in block.body.winfo_children()
                                for w in row.winfo_children() if isinstance(w, tk.Label)])
    block.w["setup"].invoke()
    assert cards.is_set_up(project, "bugs") and "fixes" in block.w
    pick(block, "fixes", "25")
    assert block.panel.fixes == 25

    spec = project / "docs" / "specs" / "demo"
    spec.mkdir(parents=True)
    for name in ("spec.md", "plan.md", "tasks.md"):
        (spec / name).write_text("- [ ] T001 x\n", encoding="utf-8")
    cards.set_up(project, "spec")
    pick_kind(block, "Code Spec")
    pick(block, "feature", "demo")
    pick(block, "team", "Four roles")
    assert (block.panel.feature, block.panel.team) == ("demo", "4-pack")

    called: list = []
    monkeypatch.setattr(service, "run_project_implementation_loop_check", lambda root: called.append(root) or {"ok": True})
    monkeypatch.setattr(cards, "status", lambda root, panel: cards.Status("x", True, 0, 1, "check"))
    deck.draw()
    press(block, "Run checks")
    assert called == [deck.root_path()] and block.message.get() == "Run checks: done."


def test_the_wheel_over_a_drop_down_scrolls_and_does_not_pick(deck) -> None:
    deck.app._controls_canvas = tk.Canvas(deck.app.root)
    block = deck.add_block()
    add(block, "Run tests")  # rebuilds the settings

    boxes = [w for w in block.w.values() if isinstance(w, ttk.Combobox)] + [block.kind_box]
    assert len(boxes) > 3
    for box in boxes:  # "break" keeps ttk's own wheel handler from changing the choice
        assert "break" in box.bind("<MouseWheel>"), box.get()
    assert block.kind_box.bind("<MouseWheel>").count("on_wheel") == 1, "bound once, not on every redraw"


def test_the_chat_list_follows_renames_and_keeps_same_named_entries_apart(deck, monkeypatch) -> None:
    open_chats = {"Planner": "session-1"}
    deck.app.controls_chat_choices = lambda chats: dict(open_chats)
    monkeypatch.setattr(controls_deck, "other_agents", lambda root: {"Planner": "pager:other"})
    deck.refresh_chats()
    assert deck._targets == {"Planner": "session-1", "Planner [2]": "pager:other"}

    deck.chat_var.set("Planner")
    deck.chat_box.event_generate("<<ComboboxSelected>>")
    open_chats.clear()
    open_chats["Planner, renamed"] = "session-1"
    deck.refresh_chats()
    assert deck.chat == "session-1" and deck.chat_var.get() == "Planner, renamed"

    open_chats.clear()
    deck.refresh_chats()  # as when the list is opened
    block = steps(deck)
    assert deck.chat == "" and "renamed" not in block.sentence.cget("text")


def test_stop_cannot_be_switched_off_the_screen(deck, monkeypatch) -> None:
    sender(monkeypatch, [])
    cards.set_up(deck.test_project, "bugs")
    block = steps(deck)
    add(block, "Run tests")
    ready_chat(deck)
    block.run()

    pick_kind(block, "Bug hunt")
    assert block.panel.mode == "steps" and block.kind_var.get() == "Agnostic loop"
    pick(block, "saved", "Bug sweep")
    assert block.panel.mode == "steps" and "Stop it first" in block.message.get()
    assert "■ Stop after this step" in buttons(block)

    deck.add_block()  # another agnostic block can carry Stop
    pick_kind(block, "Bug hunt")
    assert block.panel.mode == "bugs"
    assert "■ Stop after this step" in buttons(deck.blocks[-1])


def test_a_declined_run_leaves_the_progress_on_the_running_block(deck, monkeypatch) -> None:
    sender(monkeypatch, [])
    monkeypatch.setattr(controls_deck.dialogs, "ask", lambda *a, **k: False)
    first, second = steps(deck), deck.add_block()
    add(first, "Run tests")
    add(second, "Review code")
    ready_chat(deck)
    first.run()
    second.run()  # asks to replace; the answer is no

    assert second.message.get() == "Nothing was sent."
    assert "■ Stop after this step" in buttons(first) and buttons(second) == ["▶ Run"]
    assert agnostic_loop.peek_state(deck.test_project)["sequence"] == ["Run tests"]


def test_a_project_folder_that_vanishes_is_said_and_the_settings_are_kept(deck) -> None:
    block = steps(deck)
    add(block, "Run tests")
    here = deck.test_project
    away = here.with_name("moved")
    here.rename(away)
    deck.draw()

    assert "cannot be found" in deck.project.cget("text")
    assert str(block.kind_box.cget("state")) == "disabled" and str(block.run_buttons[0].cget("state")) == "disabled"
    assert str(deck.add_button.cget("state")) == "disabled"

    away.rename(here)
    deck.draw()
    assert "Runs on" in deck.project.cget("text") and block.panel.steps == ["Run tests"]
    assert str(block.kind_box.cget("state")) == "readonly"


def test_keyboard_focus_follows_the_step_being_moved(deck) -> None:
    block = steps(deck)
    add(block, "Review code", "Run tests", "Update docs")
    deck.app.root.deiconify()
    block.w["up2"].focus_force()
    deck.app.root.update()
    if deck.app.root.focus_get() is not block.w["up2"]:
        pytest.skip("this desktop would not give the window focus")

    block.w["up2"].invoke()
    deck.app.root.update()
    assert deck.app.root.focus_get() is block.w["up1"]
    block.w["up1"].invoke()
    deck.app.root.update()
    assert block.panel.steps == ["Update docs", "Review code", "Run tests"]
    assert deck.app.root.focus_get() is block.w["down0"], "at the top, up is off: focus goes to down"


def test_tab_moves_through_a_step_row_left_to_right(deck) -> None:
    block = steps(deck)
    add(block, "Review code", "Run tests")
    row = block.w["up1"].master
    order = [w for w in row.winfo_children() if isinstance(w, ttk.Button)]  # traversal follows this

    assert order == [block.w["up1"], block.w["down1"], block.w["drop1"]]


def test_a_saved_count_no_engine_takes_is_not_shown(deck) -> None:
    for bad in (-4, 0, 10**12):
        cards.save_combination(deck.test_project, f"n{bad}",
                               {"mode": "steps", "steps": ["Run tests"], "rounds": bad, "fixes": bad})
    block = steps(deck)
    deck.draw()
    for bad in (-4, 0, 10**12):
        pick(block, "saved", f"n{bad}")
        assert (block.panel.rounds, block.panel.fixes) == (3, 50)


def test_a_file_that_cannot_be_written_is_said(deck, monkeypatch) -> None:
    def locked(*args, **kwargs):
        raise OSError("read only")

    asked: list = []
    monkeypatch.setattr(controls_deck.dialogs, "ask_name", lambda *a, **k: asked.append(k["keep"]) or None)
    monkeypatch.setattr(controls_deck.dialogs, "ask", lambda *a, **k: True)
    block = steps(deck)
    add(block, "Run tests")
    block.w["save"].invoke()
    block.add_step(controls_deck.OWN_STEP)
    monkeypatch.setattr(cards, "save_combination", locked)
    monkeypatch.setattr(agnostic_loop, "add_own_step", locked)
    assert "Could not write" in asked[0]("New", "")
    assert "Could not write" in asked[1]("Mine", "do it")

    pick(block, "saved", "Code review")
    monkeypatch.setattr(cards, "delete_saved", locked)
    block.w["delete"].invoke()
    assert "Could not delete" in block.message.get()


def test_a_chat_list_that_cannot_be_read_does_not_close_the_chat(deck, monkeypatch) -> None:
    deck.pick_chat("session-1", "Planner")

    def broken(root):
        raise OSError("locked")

    monkeypatch.setattr(controls_deck.pager_onboard, "open_chats", broken)
    deck.look_button.invoke()

    assert deck.chat == "session-1" and "Cannot list chats" in deck.message.get()


def test_a_bug_hunt_outside_cursor_is_told_to_carry_itself_on(deck, monkeypatch) -> None:
    project = deck.test_project
    cards.set_up(project, "bugs")
    monkeypatch.setattr(cards, "_loop_in_progress", lambda root, phrase: False)
    panel = cards.Panel(mode="bugs")

    in_cursor = cards.prepare_or_ask(project, panel, set())
    assert in_cursor.ok and not in_cursor.note
    assert not (project / ".hive" / "bug-hunt" / "MANUAL.md").exists()

    elsewhere = cards.prepare_or_ask(project, panel, {cards.NO_HOOK})
    assert elsewhere.ok and "MANUAL.md" in elsewhere.note
    assert not set(elsewhere.line) & set('"&|<>^%\r\n'), "safe on an editor's one-line command"
    assert (project / ".hive" / "bug-hunt" / "MANUAL.md").is_file()
    assert (project / ".hive" / "bug-hunt" / "bug_hunt_continue.py").is_file()
    assert not (project / ".claude").exists(), "no editor settings are changed"


def test_run_tells_preparation_when_the_target_has_no_hook(deck, monkeypatch) -> None:
    seen: list = []
    monkeypatch.setattr(cards, "prepare_or_ask",
                        lambda root, panel, answers, chat="": seen.append(set(answers)) or cards.Prepared(error="x"))
    deck.app._offer_execute_hooks = lambda inst, root: True
    block = steps(deck)
    add(block, "Run tests")
    deck.pick_chat("session-1", "Planner")
    block.run()
    ready_chat(deck, "ide:cursor")
    block.run()
    ready_chat(deck, "ide:zed")
    block.run()

    assert seen == [{cards.NO_HOOK}, set(), {cards.NO_HOOK}]


def test_a_hunt_between_its_flags_still_reads_as_running(tmp_path: Path) -> None:
    cards.set_up(tmp_path, "bugs")
    hunt = tmp_path / ".hive" / "bug-hunt"
    (hunt / "continue.json").write_text('{"active": false, "committed": 3, "ceiling": 50}', encoding="utf-8")
    panel = cards.Panel(mode="bugs")
    assert cards.status(tmp_path, panel).text == cards.Status().text

    (hunt / "owner.json").write_text(f'{{"host": "cursor", "session": "s", "at": {time.time()}}}', encoding="utf-8")
    assert cards.status(tmp_path, panel).text == "Running: 3 of 50 fixes committed."
    assert cards.prepare_or_ask(tmp_path, panel, set()).ask.key == "send_anyway"

    (hunt / "owner.json").write_text(f'{{"at": {time.time() - cards.HUNT_HELD_SECONDS - 1}}}', encoding="utf-8")
    assert cards.status(tmp_path, panel).text == cards.Status().text, "a chat long gone does not hold it"


def test_a_long_refusal_is_listed_and_says_where_commands_go() -> None:
    from hive_planner.launcher.controls_deck import _why_not

    assert _why_not("blocked") == "Nothing was sent: blocked"
    said = _why_not("spec.md missing Assumptions section; commands.json missing build")
    assert said.splitlines() == [
        "Nothing was sent. These are missing or need fixing:",
        "• spec.md missing Assumptions section",
        "• commands.json missing build",
        "Build and test commands go in .hive/implementation-loop/commands.json.",
    ]


def test_an_answer_below_the_window_is_scrolled_into_view(deck, monkeypatch) -> None:
    block = steps(deck)
    moved: list[float] = []

    class Page:  # a window 400 high at the top of a page 2000 high
        def winfo_rooty(self) -> int: return 0
        def winfo_height(self) -> int: return 400
        def bbox(self, _what): return (0, 0, 500, 2000)
        def canvasy(self, _y) -> int: return 0
        def yview_moveto(self, fraction) -> None: moved.append(fraction)

    monkeypatch.setattr(deck.app, "_controls_canvas", Page(), raising=False)
    at = {"run": 300, "note": 420}
    for name, widget in (("run", block.run_row), ("note", block.note)):
        monkeypatch.setattr(widget, "winfo_rooty", lambda name=name: at[name])
    monkeypatch.setattr(block.note, "winfo_height", lambda: 40)
    monkeypatch.setattr(block.note, "winfo_viewable", lambda: True)

    block._show_answer()
    assert moved == [68 / 2000]  # 60 below the window, and a little room
    at["run"] = -50  # scrolled away from this block: leave the page alone
    block._show_answer()
    assert len(moved) == 1


def test_the_chat_picker_says_it_is_for_the_loops(deck) -> None:
    """R30."""

    def texts(widget):
        for child in widget.winfo_children():
            options = child.keys()  # Tk widgets have no "in" of their own
            if "text" in options:
                yield str(child.cget("text"))
            yield from texts(child)

    shown = list(texts(deck.frame))
    assert "Loops" in shown and "Send loops to" in shown and "Each loop's Run sends its command to this chat." in shown
    assert deck.look_button.cget("text") == "↻ Refresh chats" and "Send loops to" in controls_deck.NEEDS_CHAT


def test_bug_hunt_light_takes_typed_settings_and_sends_the_chat_to_its_file(deck, monkeypatch) -> None:
    block = steps(deck)
    pick_kind(block, "Bug hunt light")
    assert {"focus", "loops", "pause", "saved"} <= set(block.w) and "setup" not in block.w
    block.w["focus"].var.set("saving the config")
    block.w["loops"].var.set("12")
    block.w["pause"].var.set("7")
    assert (block.panel.focus, block.panel.loops, block.panel.pause) == ("saving the config", 12, 7)
    assert str(block.w["loops"].cget("state")) == "normal", "a number can be typed"

    sent: list = []
    sender(monkeypatch, sent)
    ready_chat(deck)
    press(block, "Run")
    assert [(loop, name) for loop, name, _note in sent] == [("Bug hunt light", "agent:builder")]
    text = (deck.test_project / bug_hunt_light.run_path("agent:builder")).read_text(encoding="utf-8")
    assert "Loops: 12. Seconds between loops: 7." in text and "saving the config" in text
    assert "time.sleep(7)" in text
    status = subprocess.run(["git", "-C", str(deck.test_project), "status", "--porcelain", "-uall"],
                            capture_output=True, text=True, check=True).stdout
    assert "bug-hunt-light/RUN" not in status


def test_each_chat_gets_its_own_bug_hunt_light_run_file(tmp_path: Path) -> None:
    first = cards.prepare_or_ask(tmp_path, cards.Panel(mode="light", loops=3), set(), "pager:ag-a")
    second = cards.prepare_or_ask(tmp_path, cards.Panel(mode="light", loops=40), set(), "ide:vscode")
    assert first.file != second.file
    assert "Loops: 3." in (tmp_path / first.file).read_text(encoding="utf-8")
    assert first.file in page_body("bug hunt light", tmp_path, file=first.file)


@pytest.mark.parametrize(("key", "typed"), [("loops", "0"), ("loops", "101"), ("loops", ""), ("pause", "601"),
                                            ("pause", "two")])
def test_bug_hunt_light_will_not_run_on_a_number_out_of_range(deck, key: str, typed: str) -> None:
    block = steps(deck)
    pick_kind(block, "Bug hunt light")
    block.w[key].var.set(typed)
    assert block.w[key].var.get() == typed, "what was typed stays"
    assert str(block.run_buttons[0].cget("state")) == "disabled"
    assert block.sentence.cget("text").startswith("Type ")


def test_bug_hunt_light_message_cannot_start_the_full_hunt(tmp_path: Path) -> None:
    from hive_planner import bug_hunt_light
    from hive_planner.bug_hunt import is_bug_hunt_request
    from hive_planner.launcher import ide_targets
    from hive_planner.launcher.chat_target import EXECUTE_PHRASES
    from hive_planner.launcher.cursor_chat_delivery import command_rel

    phrase = EXECUTE_PHRASES[cards.LOOP_NAMES["light"]]
    assert phrase == bug_hunt_light.PHRASE
    rel = command_rel(tmp_path, phrase)
    assert rel == bug_hunt_light.RUN_PATH.as_posix()
    for said in (page_body(phrase, tmp_path / "p"), ide_targets.command_text(phrase, rel)):
        assert not is_bug_hunt_request(said), said


@pytest.mark.parametrize("said", [
    "bug hunt light", "light bug hunt", "Bug Hunt Light 10 loops", "run a light bug hunt", "/bug-hunt-light",
    "bughunt light", "light bughunt", "bug light hunt", "lightweight bug hunt", "bug hunt lite",
    "light-weight bug hunting on the parser", "please do a bug hunt (light)", "light hunt for bugs",
    "bug_hunt_light", 'run bug hunt "light"', "bug hunt [light]", "bug hunt in light mode", "bug hunt, light version",
])
def test_any_pairing_of_light_and_bug_hunt_is_the_light_loop(said: str) -> None:
    from hive_planner.bug_hunt import is_bug_hunt_request
    from hive_planner.bug_hunt_light import is_light_request

    assert is_light_request(said) and not is_bug_hunt_request(said)


@pytest.mark.parametrize("said", [
    "bug hunt", "run a bug hunt", "run a bug hunt, light on commentary", "hunt for bugs in the light theme",
    "do a bug hunt lightly", "highlight bug hunt", "bug hunt the light theme",
    "bug hunt the flight code", "twilight bug hunt", "run a bug hunt. light theme only",
])
def test_the_full_hunt_still_starts(said: str) -> None:
    from hive_planner.bug_hunt_light import is_light_request

    assert not is_light_request(said)


def test_run_and_update_install_the_typed_command_and_keep_a_persons_own_file(tmp_path: Path) -> None:
    from hive_planner import bootstrap, bug_hunt_light

    own = tmp_path / ".claude" / "commands" / "bug-hunt-light.md"
    own.parent.mkdir(parents=True)
    own.write_text("mine\n", encoding="utf-8")
    written: list[str] = []
    warnings: list[str] = []
    bootstrap._add_missing_loops(tmp_path, written=written, warnings=warnings, refresh_stats={})
    assert not warnings
    for rel in (bug_hunt_light.COMMAND_PATH, bug_hunt_light.RULE_PATH, Path(".claude/rules/bug-hunt-light.md")):
        assert (tmp_path / rel).is_file(), rel
    assert own.read_text(encoding="utf-8") == "mine\n"
    assert bug_hunt_light.install(tmp_path) == [], "a second install changes nothing"


def test_bug_hunt_light_settings_are_saved_and_loaded(deck) -> None:
    project = deck.test_project
    panel = cards.Panel(mode="light", focus="timeouts", loops=9, pause=0)
    assert cards.save_combination(project, "quick", panel.combination()) is None
    block = steps(deck)
    pick_kind(block, "Bug hunt light")
    pick(block, "saved", "quick")
    assert (block.w["focus"].var.get(), block.w["loops"].var.get(), block.w["pause"].var.get()) == ("timeouts", "9", "0")
    assert "go straight on" in bug_hunt_light.run_text(9, 0, "")


def test_bug_hunt_light_still_runs_when_the_typed_command_cannot_be_installed(tmp_path: Path, monkeypatch) -> None:
    def refuse(_root: Path) -> list[str]:
        raise PermissionError("read-only")

    monkeypatch.setattr(cards.bug_hunt_light, "install", refuse)
    assert cards.prepare_or_ask(tmp_path, cards.Panel(mode="light", loops=1), set()).ok
    assert (tmp_path / bug_hunt_light.RUN_PATH).is_file()


def test_update_does_not_bring_back_a_removed_bug_hunt_light(tmp_path: Path) -> None:
    from hive_planner import bootstrap

    bootstrap._add_missing_loops(tmp_path, written=[], warnings=[], refresh_stats={})
    (tmp_path / bug_hunt_light.RULE_PATH).unlink()
    stats: dict = {}
    bootstrap._add_missing_loops(tmp_path, written=[], warnings=[], refresh_stats=stats)
    assert "Bug hunt light" not in stats.get("added_loops", [])
    assert not (tmp_path / bug_hunt_light.RULE_PATH).exists()


def test_bug_hunt_light_run_copies_the_typed_rule_for_other_editors(tmp_path: Path) -> None:
    from hive_planner.launcher import ide_agent_files

    ide_agent_files._record(tmp_path, "vscode")
    assert cards.prepare_or_ask(tmp_path, cards.Panel(mode="light"), set(), "pager:x").ok
    assert (tmp_path / ".github" / "instructions" / "bug-hunt-light.instructions.md").is_file()


def test_a_failed_bug_hunt_light_send_still_copies_this_runs_file(tmp_path: Path, monkeypatch) -> None:
    from hive_planner import pager
    from hive_planner.launcher.chat_target import execute_controls
    from hive_planner.launcher.claude_chat_delivery import ClaudeChatTarget

    prepared = cards.prepare_or_ask(tmp_path, cards.Panel(mode="light", loops=40), set(), "pager:x")

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(pager, "load_config", refuse)
    target = ClaudeChatTarget(anyway=True, file=prepared.file)
    assert execute_controls("Bug hunt light", "pager:x", tmp_path, target) == "failed"
    assert prepared.file in target.clipboard


def test_the_look_for_box_is_as_tall_as_a_press_target(deck) -> None:
    block = steps(deck)
    pick_kind(block, "Bug hunt light")
    deck.app.root.geometry("900x700")
    deck.app.root.deiconify()
    deck.app.root.update()
    assert block.w["focus"].winfo_height() >= 44


def test_an_emoji_split_into_halves_is_written_whole() -> None:
    assert "bee \U0001f41d" in bug_hunt_light.run_text(1, 0, "bee \ud83d\udc1d")
    assert bug_hunt_light.run_text(1, 0, "lone \ud83d").encode("utf-8")


def test_ui_diag_reads_the_real_deck(deck) -> None:
    """The `ui.diag` parts for Controls read the live deck and blocks without error (MCP diagnostics)."""
    from hive_planner.launcher import agent_control

    deck.app._controls_deck = deck
    out = agent_control._dispatch_on_ui(deck.app, "ui.diag", {"name": "controls", "deep": True})
    assert out["ok"] and out["data"]["blocks"] == len(deck.blocks) == 2
    blocks = out["children"]["controls.blocks"]
    assert blocks["ok"], blocks
    first = blocks["data"]["blocks"][0]
    assert first["mode"] == "steps" and first["set_up"] is True and "status" in first
    assert [b["mode"] for b in blocks["data"]["blocks"]] == ["steps", "spec"]
    assert out["children"]["controls.chat"]["ok"]


def test_ctl_controls_drive_the_real_deck(deck, monkeypatch) -> None:
    """Named controls change the live blocks; a guarded one waits for confirm (MCP emergency control)."""
    from hive_planner.launcher import agent_control, ui_ctl

    monkeypatch.setattr(agent_control, "_marshal", lambda app, fn, timeout=0: fn())  # this thread is the window's
    monkeypatch.setitem(ui_ctl._mode, "value", "full")
    deck.app._controls_deck = deck

    def ctl(name, confirm=False, **args):
        return agent_control.dispatch_app_action(deck.app, "ctl.run", {"name": name, "arguments": args, "confirm": confirm})

    assert ctl("controls.set", index=0, setting="rounds", value="4")["ok"] and deck.blocks[0].panel.rounds == 4
    refused = ctl("controls.set", index=0, setting="rounds", value=9999)
    assert refused["ok"] is False and deck.blocks[0].panel.rounds == 4
    assert ctl("controls.set", index=0, setting="feature")["error"] == "value is required"
    assert ctl("controls.set", index=0, setting="bogus", value=1)["ok"] is False
    assert ctl("controls.fold", index=1)["folded"] is False
    deck.busy = True
    assert ctl("controls.unstick")["error"] == "confirm_required" and deck.busy
    assert ctl("controls.unstick", confirm=True)["was_busy"] is True and not deck.busy
    assert ctl("controls.add_block", mode="light", confirm=True)["blocks"] == 3
    assert ctl("controls.remove_block", index=2, confirm=True)["blocks"] == 2
    assert ctl("controls.fold", index=7)["ok"] is False
    one = agent_control._dispatch_on_ui(deck.app, "ui.diag", {"name": "controls.block.1"})
    assert one["ok"] and one["data"]["mode"] == "spec" and one["data"]["index"] == 1
    tails = agent_control._dispatch_on_ui(deck.app, "ui.diag", {"name": "controls.block"})
    assert tails["data"]["tails"] == ["0", "1"]


def test_ui_diag_all_is_strict_json_with_a_real_deck(deck) -> None:
    """The control plane sends with json.dumps and no fallback: one Path or set in a part would fail the reply."""
    import json

    from hive_planner.launcher import agent_control

    deck.app._controls_deck = deck
    deck.app._home_log_history = ["a line"]
    out = agent_control._dispatch_on_ui(deck.app, "ui.diag", {"name": "all"})
    text = json.dumps(out)
    assert len(text) < 400_000
    bad: dict[str, str] = {}

    def walk(part: dict) -> None:
        if not part["ok"]:
            bad[part["name"]] = part["error"]
        for child in (part.get("children") or {}).values():
            if isinstance(child, dict):
                walk(child)

    for part in out["parts"].values():
        walk(part)
    assert not bad, bad
