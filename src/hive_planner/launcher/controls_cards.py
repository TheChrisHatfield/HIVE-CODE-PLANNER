"""The Controls button panel without widgets (controls-cards spec).

Saved combinations live in the project at `.hive/controls-saved.json`. That file is kept
outside the loop folders: a loop's folder marks "this project had that loop".
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from hive_planner import agnostic_loop, bug_hunt, bug_hunt_hosts, bug_hunt_light
from hive_planner import implementation_loop as coding
from hive_planner.launcher.cursor_chat_delivery import _loop_in_progress
from hive_planner.launcher.ide_agent_files import refresh_agent_files
from hive_planner.text_files import read_json_object

SAVED_PATH = Path(".hive") / "controls-saved.json"
MAX_SAVED = 8
HUNT_HELD_SECONDS = 7200  # how long the hunt's hook lets a silent chat keep it
NO_HOOK = "no_hook"  # an answer the panel gives itself: the picked target is not Cursor
SPEC_HOOK = Path(".cursor") / "hooks" / "implementation_loop_continue.py"
MODES = {"steps": "Agnostic loop", "spec": "Code Spec", "bugs": "Bug hunt", "light": "Bug hunt light"}
# the loop name the delivery adapter knows
LOOP_NAMES = {"bugs": "Bug hunt", "spec": "CodeSpec", "steps": "Agnostic loop", "light": "Bug hunt light"}
FIX_CHOICES = (10, 25, 50, 100)
ROUND_CHOICES = (1, 3, 5, 10)
LOOP_CHOICES = (3, 5, 10, 25)  # Bug hunt light: these are offers, any number in range can be typed
PAUSE_CHOICES = (0, 2, 10, 30)
MAX_LOOPS = bug_hunt_light.MAX_LOOPS
MAX_PAUSE = bug_hunt_light.MAX_PAUSE
TEAMS = {"1-pack": "One agent", "4-pack": "Four roles"}
# button -> what the chat is told
WHERE = {"Whole project": "", "Changed files": "the files changed since the last commit"}

DEFAULT_SAVED: dict[str, dict[str, Any]] = {
    "Code review": {"mode": "steps", "steps": ["Review code", "Fix findings", "Run tests"],
                    "where": "Changed files", "rounds": 5},
    "Bug sweep": {"mode": "bugs", "fixes": 25},
}


def load_saved(root: Path) -> dict[str, dict[str, Any]]:
    data = read_json_object(root / SAVED_PATH)
    if data is None:
        return {name: dict(body) for name, body in DEFAULT_SAVED.items()}
    return {str(name): body for name, body in data.items() if isinstance(body, dict)}


def _write_saved(root: Path, saved: dict[str, dict[str, Any]]) -> None:
    path = root / SAVED_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def saved_is_damaged(root: Path) -> bool:
    """The file is there and unreadable: writing now would drop what is in it."""
    return (root / SAVED_PATH).exists() and read_json_object(root / SAVED_PATH) is None


def save_combination(root: Path, name: str, combination: dict[str, Any]) -> str | None:
    """Store a combination under `name`. Returns why it was refused, or None."""
    name = " ".join(name.split())
    if not name or len(name) > 30:
        return "a name is 1 to 30 characters"
    saved = load_saved(root)
    if name not in saved and len(saved) >= MAX_SAVED:
        return f"there is room for {MAX_SAVED} saved combinations; delete one first"
    if saved_is_damaged(root):
        return f"{SAVED_PATH.as_posix()} cannot be read, so nothing was saved. Fix or delete that file."
    saved[name] = combination
    _write_saved(root, saved)
    return None


def delete_saved(root: Path, name: str) -> None:
    saved = load_saved(root)
    if saved.pop(name, None) is not None and not saved_is_damaged(root):
        _write_saved(root, saved)


@dataclass
class Panel:
    """The buttons that are down. `chat` is not here: a saved combination never names one."""

    mode: str = "steps"
    steps: list[str] = field(default_factory=list)  # press order is run order
    where: str = "Whole project"
    rounds: int = 3
    fixes: int = 50
    feature: str = ""
    team: str = "1-pack"
    focus: str = ""  # Bug hunt light: what to look for, as typed
    loops: int = 5
    pause: int = 2

    def toggle(self, name: str) -> None:
        if name in self.steps:
            self.steps.remove(name)
        elif len(self.steps) < agnostic_loop.MAX_STEPS:
            self.steps.append(name)

    def combination(self) -> dict[str, Any]:
        keys = {"steps": ("steps", "where", "rounds"), "bugs": ("fixes",), "spec": ("feature", "team"),
                "light": ("focus", "loops", "pause")}[self.mode]
        data = asdict(self)
        return {"mode": self.mode, **{key: data[key] for key in keys}}

    def apply(self, combination: dict[str, Any]) -> None:
        """Press the buttons a saved combination names. A value of the wrong kind is skipped."""
        for key, value in combination.items():
            current = getattr(self, key, None)
            if current is None or not isinstance(value, type(current)) or isinstance(value, bool):
                continue
            if key == "mode" and value not in MODES:
                continue
            limit = {"rounds": agnostic_loop.MAX_ROUNDS, "fixes": bug_hunt.MAX_ITERATIONS}.get(key)
            if limit and not 1 <= value <= limit:  # the engine would refuse it at Run
                continue
            if key == "loops" and not 1 <= value <= MAX_LOOPS:
                continue
            if key == "pause" and not 0 <= value <= MAX_PAUSE:
                continue
            if key == "team" and value not in TEAMS:
                continue
            if key == "where" and value not in WHERE and not value.strip():
                continue
            if key == "steps":
                value = list(dict.fromkeys(str(v) for v in value))[: agnostic_loop.MAX_STEPS]
            setattr(self, key, value)

    def missing(self) -> str:
        """What still has to be pressed before Run, or ""."""
        if self.mode == "steps" and not self.steps:
            return "Add at least one step."
        if self.mode == "spec" and not self.feature:
            return "Pick a feature."
        if self.mode == "light" and not 1 <= self.loops <= MAX_LOOPS:
            return f"Type how many loops, 1 to {MAX_LOOPS}."
        if self.mode == "light" and not 0 <= self.pause <= MAX_PAUSE:
            return f"Type the seconds between loops, 0 to {MAX_PAUSE}."
        return ""

    def sentence(self, chat: str = "") -> str:
        if self.missing():
            return self.missing()
        if self.mode == "steps":
            times = "time" if self.rounds == 1 else "times"
            where = self.where.lower() if self.where in WHERE else self.where
            what = f"{' → '.join(self.steps)}, {self.rounds} {times}, on {where}"
        elif self.mode == "bugs":
            what = f"Find and fix bugs until {self.fixes} are fixed"
        elif self.mode == "light":
            loops = "loop" if self.loops == 1 else "loops"
            what = f"Search, fix and review: {self.loops} {loops}, {self.pause} s apart"
        else:
            what = f"Build {self.feature} with {TEAMS.get(self.team, self.team).lower()}"
        return f"{what}, in {chat}." if chat else f"{what}. Now pick a chat."

    def where_text(self) -> str:
        return WHERE.get(self.where, self.where)


def features(root: Path) -> list[str]:
    """Features that have a spec, a plan, and a task list."""
    specs = root / "docs" / "specs"
    if not specs.is_dir():
        return []
    return sorted(
        folder.name for folder in specs.iterdir()
        if all((folder / name).is_file() for name in ("spec.md", "plan.md", "tasks.md"))
    )


def is_set_up(root: Path, mode: str) -> bool:
    if mode == "light":
        return True  # nothing to install: Run writes the one file it needs
    if mode == "bugs":
        return not bug_hunt.missing_bug_hunt_artifacts(root)
    if mode == "spec":
        return (root / coding.COMMAND_PATH).is_file() or (root / coding.RULE_PATH).is_file()
    return not agnostic_loop.missing_agnostic_loop_artifacts(root)


def set_up(root: Path, mode: str) -> str:
    """Install one loop the user asked for. Returns why it failed, or ""."""
    try:
        if mode == "bugs":
            bug_hunt.install_bug_hunt(root, force=True, **bug_hunt.installed_run_settings(root))
        elif mode == "spec":
            coding.install_implementation_loop(root, coding.read_installed_pack(root) or coding.PACK_1)
        else:
            agnostic_loop.install_agnostic_loop(root)
    except (OSError, ValueError, bug_hunt.BugHuntError) as exc:
        return str(exc)
    try:
        refresh_agent_files(root)  # other IDEs' chats read copies of the rules and commands
    except OSError:
        pass  # Home -> Update reports a copy that cannot be written
    return "" if is_set_up(root, mode) else "setup did not finish"


@dataclass
class Question:
    """A yes/no the user must answer before Run goes on. Saying yes adds `key` to the answers."""

    key: str
    title: str
    text: str
    button: str


@dataclass
class Prepared:
    """The result of getting a loop ready. Only `ok` means a command may be sent."""

    ok: bool = False
    error: str = ""
    ask: Question | None = None
    note: str = ""  # told to the chat with the start phrase
    line: str = ""  # the same in a few plain words, for an editor's one-line command
    file: str = ""  # the file the chat is to read, when it is not the loop's usual command file


def prepare(root: Path, panel: Panel, answers: set[str], chat: str = "") -> Prepared:
    """Ready the loop for the pressed buttons. Nothing is sent from here."""
    if panel.missing():
        return Prepared(error=panel.missing())
    if not is_set_up(root, panel.mode):
        return Prepared(error="This project is not set up for this yet.")
    try:
        if panel.mode == "light":
            return _prepare_light(root, panel, chat)
        ready = {"steps": _prepare_steps, "bugs": _prepare_bugs, "spec": _prepare_spec}
        return ready[panel.mode](root, panel, answers)
    except (OSError, ValueError, bug_hunt.BugHuntError, coding.CoordinatorError) as exc:
        return Prepared(error=str(exc))


def _busy_question() -> Question:
    return Question("send_anyway", "A chat is already working on this",
                    "If no chat is working on it any more, you can send it again.", "Send anyway")


def _same_list(state: dict[str, Any], panel: Panel) -> bool:
    return (state.get("sequence") == panel.steps and state.get("rounds") == panel.rounds
            and state.get("where") == " ".join(panel.where_text().split()))


def runs_this(root: Path, panel: Panel) -> bool:
    """The project's saved state for this loop is the one these settings describe."""
    try:
        if panel.mode == "steps":
            state = agnostic_loop.peek_state(root)
            return bool(agnostic_loop.sequence_total(state)) and _same_list(state, panel)
        if panel.mode == "spec":
            return bool(panel.feature) and coding._load_state(root).feature == panel.feature
    except (OSError, ValueError, coding.CoordinatorError):
        return False
    return False  # a project has one bug hunt, whatever a block's fix limit says


def can_continue(root: Path, panel: Panel) -> bool:
    """A stopped run of exactly these buttons, with passes left."""
    if panel.mode != "steps":
        return False
    state = agnostic_loop.peek_state(root)
    total = agnostic_loop.sequence_total(state)
    return bool(state.get("stopped")) and _same_list(state, panel) and state.get("position", 0) < total


def step_open(root: Path) -> bool:
    """A chat has begun a step and not reported it."""
    return agnostic_loop.peek_state(root).get("status") == "running"


def start_over(root: Path, *, drop_open: bool = False) -> str:
    """Forget a stopped run's place, so Run begins at the first step. Returns why it could not, or ""."""
    state = agnostic_loop.peek_state(root)
    if not (state.get("stopped") and state.get("sequence")):
        return ""
    if drop_open and state.get("status") == "running":
        agnostic_loop.stop(root, abandon=True)
    payload, code = agnostic_loop.arm_sequence(root, state["sequence"], state.get("rounds", 1),
                                               state.get("where", ""))
    return "" if code == 0 else str(payload.get("blocked_reason", "blocked"))


def _knows_step_lists(root: Path) -> bool:
    """False for a copy installed before step lists: its script and contract would ignore one."""
    marks = ((agnostic_loop.KIT_SCRIPT, "def arm_sequence("),
             (agnostic_loop.LOOP_DIR / agnostic_loop.CONTRACT_NAME, "## A step list from Controls"))
    return all(mark in (root / path).read_text(encoding="utf-8", errors="replace") for path, mark in marks)


def folder_gone(root: Path, panel: Panel) -> bool:
    """The chosen folder is not one inside this project: removed, or a hand-edited saved entry."""
    if panel.where in WHERE:
        return False
    try:
        folder = (root / panel.where).resolve()
        return not (folder.is_dir() and folder.is_relative_to(root.resolve()))
    except (OSError, ValueError):
        return True


def _prepare_steps(root: Path, panel: Panel, answers: set[str]) -> Prepared:
    if folder_gone(root, panel):
        return Prepared(error=f"The folder {panel.where} no longer exists. Choose where to work.")
    if not _knows_step_lists(root):  # not on every Run: that would undo hand edits
        agnostic_loop.install_agnostic_loop(root)
    state = agnostic_loop.peek_state(root)
    note = ("The step list is already set up: do not arm, choose, or resume. "
            "Run `py -3.11 scripts/agnostic_loop.py begin` and follow the loop contract until every step "
            "in the list is done.")
    line = "The steps are already set up, so do not arm or choose, and run every step in the list"
    step_is_open = state.get("status") == "running"
    if step_is_open and "abandon_step" not in answers:
        return Prepared(ask=Question("abandon_step", "A step is still open",
                                     "If no chat is working on it, it can be dropped.", "Drop it and run"))
    # every question comes before the first change, so a "no" leaves the list as it was
    total = agnostic_loop.sequence_total(state)
    goes_on = bool((step_is_open or state.get("stopped")) and _same_list(state, panel)
                   and state.get("position", 0) < total)
    again = False
    if not goes_on and agnostic_loop.sequence_unfinished(state):
        if _same_list(state, panel):
            # with no pass reported, an earlier press may not have reached a chat: send it
            if state.get("position", 0) and "send_anyway" not in answers:
                return Prepared(ask=_busy_question())
            again = True
        elif "replace_list" not in answers:
            return Prepared(ask=Question("replace_list", "Replace the list that is running?",
                                         "The other list has steps left.", "Replace"))
    if step_is_open:
        agnostic_loop.stop(root, abandon=True)
    if goes_on:
        payload, code = agnostic_loop.resume(root)
    elif again:
        return Prepared(ok=True, note=note, line=line)
    else:
        payload, code = agnostic_loop.arm_sequence(root, panel.steps, panel.rounds, panel.where_text(),
                                                   replace=True)
    return Prepared(ok=code == 0, error=payload.get("blocked_reason", ""), note=note, line=line)


def hunt_running(root: Path) -> bool:
    """A chat holds a bug hunt. `active` in continue.json is off for the whole of each pass (the hook uses it up),
    so the hunt's owner record counts too: written at every pass, removed when the hunt ends."""
    if _loop_in_progress(root, "bug hunt"):
        return True
    owner = read_json_object(root / ".hive" / "bug-hunt" / "owner.json") or {}
    at = owner.get("at")
    return isinstance(at, (int, float)) and not isinstance(at, bool) and time.time() - at < HUNT_HELD_SECONDS


def _prepare_bugs(root: Path, panel: Panel, answers: set[str]) -> Prepared:
    if hunt_running(root) and "send_anyway" not in answers:
        return Prepared(ask=_busy_question())
    settings = bug_hunt.installed_run_settings(root)
    hosts = bug_hunt_hosts.installed_hosts(root)
    # A message from the panel starts no stop hook outside Cursor (Claude Code's waits for a typed request),
    # so those chats carry the hunt on themselves: the hunt's manual mode.
    by_hand = NO_HOOK in answers
    add = by_hand and "manual" not in hosts
    if add or settings.get("iterations") != panel.fixes:
        chosen = (*hosts, "manual") if add else None  # None keeps the hosts already there
        bug_hunt.install_bug_hunt(root, force=True, hosts=chosen, **{**settings, "iterations": panel.fixes})
    if not by_hand:
        return Prepared(ok=True)
    return Prepared(ok=True, note=("No stop hook runs in this chat. Follow .hive/bug-hunt/MANUAL.md: do its "
                                   "step 1 first, and wherever the script or a printed instruction says to end "
                                   "the turn, run its continue command instead, until it says the hunt has ended."),
                    line="No stop hook runs here, so follow .hive/bug-hunt/MANUAL.md from step 1")


def _prepare_light(root: Path, panel: Panel, chat: str) -> Prepared:
    run = bug_hunt_light.write_run(root, panel.loops, panel.pause, panel.focus, chat)
    try:
        bug_hunt_light.install(root)  # so typing "bug hunt light" works in this project too
        refresh_agent_files(root)  # other editors' chats read copies of the rules and commands
    except (OSError, ValueError):
        pass  # the run file is written: a helper that cannot be is no reason to send nothing
    return Prepared(ok=True, file=run.as_posix())


# a refusal that names its override flag -> the question to ask
_CODESPEC_ASKS = (
    ("--allow-overlap", "allow_overlap", "Two features edit the same files"),
    ("--force-feature", "force_feature", "The loop is busy or blocked"),
    ("--allow-dirty", "allow_dirty", "This project has unsaved changes"),
)


def _prepare_spec(root: Path, panel: Panel, answers: set[str]) -> Prepared:
    installed = coding.read_installed_pack(root)
    state = coding._load_state(root)
    if (state.feature == panel.feature and state.status != "blocked" and _loop_in_progress(root, "code spec")
            and "send_anyway" not in answers):
        return Prepared(ask=_busy_question())
    changing = bool(installed) and installed != panel.team
    if changing:
        if "change_team" not in answers:
            return Prepared(ask=Question("change_team", "Change the team for this project?",
                                         f"It is set to {TEAMS[installed].lower()}.", "Change"))
        coding.install_implementation_loop(root, panel.team, force_pack=True)
    note = (f"CodeSpec is already started for feature {panel.feature}: do not run start again. "
            "Continue with `implementation-loop handoff`.")
    line = "It is already started, so do not run start again"
    # Set up installs no continuation hook, and the one a project may have added runs in Cursor only
    if NO_HOOK in answers or not (root / SPEC_HOOK).is_file():
        note += ("\nNo stop hook will ping this chat: after each commit go on to the next open task yourself, and "
                 "after a failed check repair it yourself, until the loop says the feature is complete or blocked.")
        line += ", and go on through every open task without waiting for a stop hook"
    if state.feature == panel.feature and state.status == "running":
        return Prepared(ok=True, note=note, line=line)
    started = False
    try:
        report = coding.coordinator_start(
            root, panel.feature, allow_dirty="allow_dirty" in answers,
            force_feature="force_feature" in answers, allow_overlap="allow_overlap" in answers,
        ).to_dict()
        started = report.get("ok") is not False
    finally:
        if changing and not started:  # a run that does not go out leaves the team as it was
            coding.install_implementation_loop(root, installed, force_pack=True)
    if not started:
        return Prepared(error=report.get("blocked_reason") or "blocked")
    if report.get("blocked_reason") == "complete":  # nothing left for a chat to hand off
        if report.get("next_role") != "retrospective":
            return Prepared(error=f"Every task of {panel.feature} is done. Add a task to its tasks.md, "
                                  "or pick another feature.")
        note = (f"Feature {panel.feature} is complete: do not run start or handoff. Run the retrospective in "
                ".hive/implementation-loop/retrospective.md.")
        return Prepared(ok=True, note=note, line="It is complete, so run only the retrospective")
    return Prepared(ok=True, note=note, line=line)


def _in_panel_words(refusal: str) -> str:
    """A refusal without its command-line flag: in the panel the button is the override."""
    if "Why: " in refusal:
        return "It stopped because: " + refusal.split("Why: ", 1)[1]
    return re.sub(r"\s*(?:—|;|,)?\s*(?:or )?pass `?--[a-z-]+`?[^.;]*", "", refusal).strip() or refusal


def prepare_or_ask(root: Path, panel: Panel, answers: set[str], chat: str = "") -> Prepared:
    """`prepare`, with a CodeSpec refusal that has an override turned into a question."""
    result = prepare(root, panel, answers, chat)
    for flag, key, title in _CODESPEC_ASKS:
        if not result.ok and result.ask is None and flag in result.error and key not in answers:
            return Prepared(ask=Question(key, title, _in_panel_words(result.error), "Run anyway"))
    return result


@dataclass
class Status:
    text: str = "Ready"
    running: bool = False
    done: int = 0
    total: int = 0
    next_step: str = ""  # CodeSpec only: "handoff", "check", "commit"


def status(root: Path, panel: Panel) -> Status:
    """Where the loop for this kind of work stands. Reads only."""
    try:
        if panel.mode == "steps":
            return _steps_status(root)
        if panel.mode == "light":
            return Status()  # the chat reports; Hive keeps no state for it
        if panel.mode == "bugs":
            return _bugs_status(root, panel)
        return _spec_status(root, panel)
    except (OSError, ValueError, coding.CoordinatorError) as exc:
        return Status(text=f"Cannot read the loop: {exc}")


def _steps_status(root: Path) -> Status:
    problem = agnostic_loop.catalog_problem(root)
    if problem and (root / agnostic_loop.LOOP_DIR / agnostic_loop.CATALOG_NAME).is_file():
        return Status(f"Your own steps are hidden until this is fixed: {problem}. "
                      f"The file is {(agnostic_loop.LOOP_DIR / agnostic_loop.CATALOG_NAME).as_posix()}.")
    state = agnostic_loop.peek_state(root)
    total = agnostic_loop.sequence_total(state)
    if not total:
        return Status()
    steps, done = state["sequence"], min(state.get("position", 0), total)
    if state.get("stopped"):
        still = " A step is still open." if state.get("status") == "running" else ""
        return Status(f"Stopped after {done} of {total} passes.{still}", False, done, total)
    if done >= total:
        return Status(f"Finished: all {total} passes reported. Hive has not checked the results.",
                      False, done, total)
    text = f"Round {done // len(steps) + 1} of {state.get('rounds')}: {steps[done % len(steps)]}."
    if not done and state.get("status") != "running":  # nothing has started: a chat may not have it
        text = f"Next: {text[0].lower()}{text[1:]}"
    return Status(text, True, done, total)


def _bugs_status(root: Path, panel: Panel) -> Status:
    if not hunt_running(root):
        return Status()
    data = read_json_object(root / ".hive" / "bug-hunt" / "continue.json") or {}
    fixed = data.get("committed")
    fixed = fixed if isinstance(fixed, int) else 0
    ceiling = data.get("ceiling")
    ceiling = ceiling if isinstance(ceiling, int) else panel.fixes
    return Status(f"Running: {fixed} of {ceiling} fixes committed.", True, fixed, ceiling)


def _spec_status(root: Path, panel: Panel) -> Status:
    state = coding._load_state(root)
    if not panel.feature or state.feature != panel.feature:
        return Status()
    pack = state.pack if state.pack in coding.VALID_PACKS else panel.team
    entries = coding.parse_result_entries(coding._read_result_text(root, "status"))
    rows = coding.codespec_step_states(pack, status=state.status, task=state.current_task,
                                       round_trips=state.round_trips, entries=entries)
    text = "   ".join(f"{'✓ ' if r['state'] == 'done' else '▶ ' if r['state'] == 'now' else ''}{r['label']}"
                      for r in rows)
    current = next((r["id"] for r in rows if r["state"] == "now"), "")
    step = current if current in ("check", "commit") else "handoff" if current else ""
    done = sum(r["state"] == "done" for r in rows)
    if state.status == "blocked":  # every step refuses until it is started again: say so, and why
        why = getattr(state, "blocked_reason", "") or coding.UNKNOWN_BLOCK_REASON
        text, step = f"{text}\nStopped: {why}\nFix that, then press Run.", ""
    return Status(text, state.status == "running", done, len(rows), step)


def commit_question(root: Path) -> Question:
    """Say what Commit will really do: with push on, it leaves this computer."""
    commands = read_json_object(root / coding.LOOP_DIR / "commands.json") or {}
    text = "Saves the accepted work as a git commit on this computer."
    # the commit's own two tests, so the dialog cannot say "this computer" for a commit that pushes
    if coding._push_enabled(commands) and coding._detect_push_default(root):
        text = "Saves the accepted work as a git commit and pushes it to origin."
    return Question("commit", "Commit this work?", text, "Commit")
