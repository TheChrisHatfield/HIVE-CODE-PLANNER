"""Auto organization (R140): plan a team, seat it, open a chat for each seat and brief it.

The plan is made from counts and, when a document is given, from its role table. Seats and clusters are written
in one change to the config. A chat is opened by `chat_opener`, one at a time, and the next is not opened until
the last has joined: a recipe that does not work stops the run instead of typing on.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

from hive_planner import (
    chat_opener,
    org_notice,
    pager,
    pager_clusters,
    pager_names,
    pager_onboard,
    pager_presets,
)

ORCHESTRATOR = "orchestrator"
MAX_AGENTS = 24
JOIN_TIMEOUT_S = 180.0
WAIT_S = 100  # one `wait` of a listening agent: under the 120 s many editors give a command
_DEFAULT_ROLES = (
    (ORCHESTRATOR, "Assigns, verifies, judges, records decisions, talks to the user", "Decision log, cluster brief"),
    ("spec-writer", "The only spec writer", "Spec, plan, tasks"),
    ("miner", "Mines the sources and challenges rulings", "Own notes"),
    ("builder", "Environment setup and test kits", "The folder assigned to it"),
    ("worker", "Coding tasks that are well bounded", "The files their task names"),
)


@dataclass
class Role:
    name: str
    job: str = ""
    writes: str = ""


@dataclass
class Seat:
    slot: str
    role: str
    job: str
    writes: str
    clusters: list[str] = field(default_factory=list)
    name: str = ""  # the personal name, an alias of the slot; empty for a seat that was made without one


@dataclass
class Plan:
    seats: list[Seat]
    clusters: dict[str, list[str]]  # name -> member slots
    notes: list[str] = field(default_factory=list)


def _plain(text: str) -> str:
    """Without control and invisible format characters (terminal codes, right-to-left overrides); a tab is a space."""
    return "".join(" " if c == "\t" else c for c in text if c == "\t" or unicodedata.category(c) not in ("Cc", "Cf"))


def _cell(text: str) -> str:
    """A table cell as written, less its Markdown dressing: paired code marks and bold, and `<placeholder>`
    brackets. A lone `*`, `<` or `>` (`src/*.py`, `p99 < 100`) is part of what the role says."""
    text = _plain(text)
    for pattern in (r"`([^`]*)`", r"\*\*(.+?)\*\*", r"(?<![\w/.*])\*([^*/\s][^*]*?)\*(?![\w/.*])", r"<([^<>\s][^<>]*)>"):
        text = re.sub(pattern, r"\1", text)
    return text.strip()


def _slug(text: str) -> str:
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))  # é -> e
    return re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")[:24]


def role_name(text: str) -> str:
    """A seat name from how a role is written, in a document or typed: list marks and emphasis fall away, and any
    `worker` or `coder` is the worker template."""
    text = re.sub(r"^\s*(?:\d+[.)]|[-*+\u2022])\s+", "", text)
    # whole words: an "Encoder" or a "Decoder" is a role of its own
    return "worker" if re.search(r"(?<![a-z])(?:worker|coder)s?(?![a-z])", text, re.IGNORECASE) else _slug(_cell(text))


def tab_name(seat: Seat) -> str:
    """What the seat's chat is called in the editor: its role's seat, an underscore, its personal name."""
    return f"{seat.slot}_{seat.name}" if seat.name else seat.slot


def _rename(seat: Seat) -> str:
    return (f"Name this chat exactly `{tab_name(seat)}`, with your rename tool if you have one: I am asking for that "
            "name.")


def team_name(typed: str | None, root: Path | None, roles: list[Role] | None = None) -> str:
    """The main cluster's name: as typed, else the repo's folder name. `team` when the folder's name is already an
    agent's (a role, a worker, a slot or alias of this project): nobody typed it, so it must not be refused."""
    if typed and typed.strip():
        return typed
    folder = re.sub(r"^[^a-z]+", "", _slug(Path(root).resolve().name)) if root else ""
    taken = {ORCHESTRATOR, "worker", *pager.RESERVED, *(r[0] for r in _DEFAULT_ROLES), *(r.name for r in roles or ())}
    if root:
        try:
            config = pager.load_config(Path(root))
            old = config["clusters"].get("team", {}).get("members", [])
            if ORCHESTRATOR in old and folder not in config["clusters"]:
                return "team"  # the team already made under that name is carried on, not doubled
            taken |= set(config["_names"]) - set(config["clusters"])
        except (pager.PagerError, OSError):  # said properly when the config is used
            pass
    return "team" if not folder or folder in taken or re.fullmatch(r"worker-\d+", folder) else folder


def parse_roles(markdown: str, skipped: list[str] | None = None) -> list[Role]:
    """Roles from the first table whose header has `Role` and `Job`. Every `worker` or `coder` row is the one
    worker template. Empty when the document has no such table. Rows that make no seat are added to `skipped`."""
    rows, columns, fence = [], None, ""
    for line in markdown.splitlines():
        mark = re.match(r"\s*(`{3,}|~{3,})", line)
        if fence or mark:  # a table inside a code block is an example, not the roles
            if mark and not fence:
                fence = mark[1]
            elif mark and mark[1].startswith(fence):
                fence = ""
            cells = None
        elif line.strip().startswith("|"):  # `\|` is a pipe inside a cell
            cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        else:
            cells = None
        if cells is None:
            if columns:
                break
            continue
        lowered = [_cell(c).lower() for c in cells]
        if columns is None:
            if "role" in lowered and "job" in lowered:
                columns = (lowered.index("role"), lowered.index("job"),
                           next((i for i, c in enumerate(lowered) if "write" in c), None))
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        role, job, writes = columns
        first = _cell(cells[role].split("…")[0]) if role < len(cells) else ""
        name = role_name(first)
        if not re.match(r"[a-z]", name):  # "3D artist": a seat name starts with a letter
            name = re.sub(r"^[^a-z]+", "", name)
        if not name or any(r.name == name for r in rows):
            if skipped is not None and first and name != "worker":  # every coder row is the one worker: expected
                skipped.append(f"{first} ({'listed twice' if name else 'no name in the letters a to z'})")
            continue
        rows.append(Role(name, _cell(cells[job]) if job < len(cells) else "",
                         _cell(cells[writes]) if writes is not None and writes < len(cells) else ""))
    return rows


def default_roles() -> list[Role]:
    return [Role(*row) for row in _DEFAULT_ROLES]


def build_plan(agents: int, *, roles: list[Role] | None = None, name: str = "team", squads: int = 0,
               council: bool = False, root: Path | None = None) -> Plan:
    """`agents` seats in all: the orchestrator, then each named role once, then workers. `squads` splits the
    workers into that many small clusters; `council` adds one of the orchestrator and the named roles. Each seat gets
    a random personal name (`pager_names`), never one a current agent in `root`'s config has or one given out lately."""
    if not 2 <= agents <= MAX_AGENTS:
        raise pager.PagerError(f"give between 2 and {MAX_AGENTS} agents, not {agents}")
    if squads < 0:
        raise pager.PagerError("the number of small clusters cannot be negative")
    name = _slug(name)
    pager._check_slot_name(name)
    listed = roles or default_roles()
    head = next((r for r in listed if r.name == ORCHESTRATOR), Role(*_DEFAULT_ROLES[0]))
    named = [r for r in listed if r.name not in (ORCHESTRATOR, "worker")]
    worker = next((r for r in listed if r.name == "worker"), Role(*_DEFAULT_ROLES[-1]))

    def seat(slot: str, role: Role) -> Seat:
        return Seat(slot, role.name, role.job, role.writes)

    plan = Plan([seat(ORCHESTRATOR, head)], {})
    plan.seats += [seat(r.name, r) for r in named[:agents - 1]]
    if len(named) > agents - 1:
        plan.notes.append("no seat for: " + ", ".join(r.name for r in named[agents - 1:]))
    specialists = [s.slot for s in plan.seats[1:]]
    workers = [f"worker-{i}" for i in range(1, agents - len(plan.seats) + 1)]
    plan.seats += [seat(slot, worker) for slot in workers]

    seen: set[str] = set()
    for s in plan.seats:  # a seat becomes a table in the config: never the person's own, never twice
        pager._check_slot_name(s.slot)
        if s.slot in pager.RESERVED:
            raise pager.PagerError(f"{s.slot!r} is kept for the pager itself: rename that role")
        if s.slot in seen:
            raise pager.PagerError(f"two seats would be named {s.slot!r}: rename that role")
        seen.add(s.slot)
    plan.clusters[name] = [s.slot for s in plan.seats]
    if council:
        if specialists:
            plan.clusters[f"{name}-council"] = [ORCHESTRATOR, *specialists]
        else:
            plan.notes.append("no council: it needs a named role besides the orchestrator")
    if squads:
        made = min(squads, len(workers))
        if made < squads:
            plan.notes.append(f"{made} small clusters, not {squads}: there are {len(workers)} workers")
        for i in range(made):
            plan.clusters[f"{name}-squad{i + 1}"] = workers[i::made]
    taken = set(plan.clusters) & {s.slot for s in plan.seats}
    if taken:
        raise pager.PagerError(f"the cluster name {min(taken)!r} is also an agent's name: pick another")
    avoid = seen | set(plan.clusters)
    config = pager.load_config(root) if root is not None else None
    if config is not None:
        avoid |= pager_names.avoided(root, config)
    free = iter(pager_names.generate(len(plan.seats), avoid))
    for s in plan.seats:
        # a seat that is already in the config keeps its own name, as `seat_config` will keep it
        kept = config["slots"].get(s.slot, {}).get("aliases", ()) if config and s.slot in config["_names"] else ()
        s.name = next((a for a in kept if re.fullmatch(r"[a-z][a-z0-9_-]{0,23}", a)), None) or next(free, "")
        s.clusters = [c for c, members in plan.clusters.items() if s.slot in members]
    return plan


def seat_config(root: Path, plan: Plan) -> None:
    """Write the missing seats, clusters and members in one change. A seat that exists is kept as it is. A cluster
    gains members it is missing; one holding anyone outside the plan is refused."""

    def change(text: str, config: dict) -> str:
        nl = "\r\n" if "\r\n" in text else "\n"
        used = set(config["_names"]) | set(config["clusters"]) | set(plan.clusters) | {s.slot for s in plan.seats}
        blocked = used | pager_names.avoided(root, config)
        free = pager_names.generate(len(plan.seats), blocked | {s.name for s in plan.seats})  # spares, if a previewed one is taken
        for seat in plan.seats:
            held = config["_names"].get(seat.slot)
            if held is None and seat.slot not in config["clusters"]:
                text = text.rstrip("\r\n") + f"{nl}{nl}[slots.{seat.slot}]{nl}"
                if not seat.name or seat.name in blocked:  # the previewed name stands unless it is taken
                    seat.name = free.pop() if free else ""
                if seat.name:
                    blocked.add(seat.name)
                    for key, literal in (("aliases", f"[{pager_onboard.toml_str(seat.name)}]"),
                                         ("display", pager_onboard.toml_str(f"{seat.name.title()} ({seat.slot})"))):
                        text = pager_onboard.set_key_text(text, "slots", seat.slot, key, literal)
            elif held != seat.slot:
                raise pager.PagerError(f"{seat.slot!r} already names something else in {pager.CONFIG_NAME}")
            else:  # kept as it is, with the name it has
                # the name is typed into a chat as the person's words, and the config is the project's: a plain
                # word only, never whatever an alias holds
                seat.name = next((a for a in config["slots"][seat.slot]["aliases"]
                                  if re.fullmatch(r"[a-z][a-z0-9_-]{0,23}", a)), "")
        for name, members in plan.clusters.items():
            existing = config["clusters"].get(name)
            if existing is not None:
                # clusters inside it and names it cannot resolve are the person's too: rewriting would drop them
                held = {*existing["members"], *existing["children"], *existing["dangling"]}
                if not held <= set(members):  # never drop anyone, never take over someone else's cluster
                    others = ", ".join(sorted(held - set(members)))
                    raise pager.PagerError(f"cluster {name!r} already holds {others}, not in this plan: add agents "
                                           "or pick another team name")
                if held != set(members):  # the team grew, or a seat was removed and is made again
                    if existing["silo"]:
                        raise pager.PagerError(f"cluster {name!r} is sealed: unseal it before adding agents, or pick "
                                               "another team name")
                    literal = "[" + ", ".join(pager_onboard.toml_str(m) for m in members) + "]"
                    text = pager_onboard.set_key_text(text, "clusters", name, "members", literal)
                continue
            if name in config["_names"]:
                raise pager.PagerError(f"{name!r} is already an agent's name: pick another cluster name")
            literal = "[" + ", ".join(pager_onboard.toml_str(m) for m in members) + "]"
            text = pager_onboard.set_key_text(text, "clusters", name, "mode", pager_onboard.toml_str("all"))
            text = pager_onboard.set_key_text(text, "clusters", name, "members", literal)
        return text

    pager_clusters._edit(root, change)
    pager_names.record(root, [s.name for s in plan.seats], pager.load_config(root))


def _wait(root: Path, slot: str) -> tuple[str, str]:
    command = pager.command_for(root.resolve())
    return command, f"`{command} wait {slot} --one --timeout {WAIT_S}`"


def kickoff(root: Path, seat: Seat, other_ide: bool) -> str:
    """What is pasted into the new chat: how to join and get the brief. Names only, never document text."""
    command, wait = _wait(root, seat.slot)
    join = f"{command} join {seat.slot}" + (" --other-ide" if other_ide else "")
    first = ""
    if not other_ide and pager.load_config(root)["onboard"]["self_join"] == "auto":
        first = f"Run `{command} leave` (this chat may have joined by itself under a random name). "
    named = f" Your name is {seat.name.title()}." if seat.name else ""
    return (f'{tab_name(seat)}: You are agent "{seat.slot}" on this project\'s pager.{named} {_rename(seat)} {first}Run `{join}`, then {wait} to receive your '
            "role (on a timeout, run it again), and do what it says. Your role decides how long you keep waiting, "
            "also where the join output says to check only now and then. Answer pages as you would a request typed "
            "here.")


def _short(text: str, limit: int = 800) -> str:
    """A role-table cell cut to fit a page: the whole document follows the role anyway."""
    text = _plain(text)  # typed in the box as well as read from a document
    return text if len(text) <= limit else text[:limit] + " … (see the document)"


def brief(root: Path, plan: Plan, seat: Seat) -> str:
    """The seat's role, sent as the person's own page once the chat has joined."""
    wait = _wait(root, seat.slot)[1]
    called = {s.slot: f"{s.slot} ({s.name.title()})" if s.name else s.slot for s in plan.seats}
    where = "; ".join(f"{c}: {', '.join(called[m] for m in plan.clusters[c])}" for c in seat.clusters)
    lines = [f"Your name: {seat.name.title()}."] if seat.name else []
    lines += [f"Your role: {seat.role}.", f"Job: {_short(seat.job) or 'as the orchestrator assigns'}.",
              f"You may write: {_short(seat.writes) or 'only what a task names'}.", f"Your clusters: {where}.",
              "Page an agent by role or name, or a cluster by its name."]
    if pager.load_config(root)["slots"].get(seat.slot, {}).get("wake"):  # waiting would hold its turn open
        lines += [f"You are woken for each message: answer it and end your turn. Do not run {wait} to wait for more."]
    elif seat.slot == ORCHESTRATOR:
        lines += [_rename(seat)]
        main = next(iter(plan.clusters))
        lines += ["You are the orchestrator: you assign, verify and decide.",
                  f"First run {wait} once more, to take the team document if one was sent.",
                  "Then tell the person you are ready and end your turn: they will type the goal here.",
                  (f"While any work you assigned is open, run {wait} again after each page and after each timeout "
                  "(exit code 3 is normal). When the goal is met, report to the person."),
                  f"When the person says the work is over, page {main} that the team is dismissed."]
    else:
        lines += [_rename(seat), "The orchestrator assigns the work and decides.",
                  (f"Stay on the pager: after each page you handle, and after each timeout (exit code 3 is normal), "
                  f"run {wait} again."),
                  "Do not end your turn until a page from the orchestrator or the operator says the team is dismissed."]
    return "\n".join(lines)


def joined(root: Path, slot: str) -> bool:
    return bool(pager.load_config(root)["slots"].get(slot, {}).get("session"))


def _staffed(root: Path, slot: str) -> bool:
    """A chat holds the seat, or the daemon drives it (a `wake` command, such as a local model): no chat to open."""
    seat = pager.load_config(root)["slots"].get(slot, {})
    return bool(seat.get("session") or seat.get("wake"))


def reused(root: Path, plan: Plan) -> str:
    """Seats are named by role, so another team name brings the same agents: say which are already staffed."""
    held = [s.slot for s in plan.seats if _staffed(root, s.slot)]
    return f"already on the pager, used as they are (no new chat): {', '.join(held)}" if held else ""


def _briefed_file(root: Path) -> Path:
    return pager.ensure_store(root)["store"] / "org-briefed.json"


def _briefed(root: Path) -> set[str]:
    """`slot session` pairs already given their role: a seat taken by a new chat is briefed again."""
    try:
        data = json.loads(_briefed_file(root).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return set()
    return {k for k in data if isinstance(k, str)} if isinstance(data, list) else set()


def _forget(root: Path, slot: str) -> None:
    """A new chat is being opened for the seat: whatever the last holder was sent, this one has not been. Its
    session cannot tell them apart (`ide-<name>` is the same every time)."""
    pager._write_small(_briefed_file(root), json.dumps(sorted(k for k in _briefed(root) if k.split(" ")[0] != slot)))


def _brief_seat(root: Path, plan: Plan, seat: Seat, cartridge: str | None) -> None:
    """Send the role, and the document, once each to the chat now holding the seat. Each is noted as it goes, so
    a document that fails or is added later does not send the role again."""
    who = f"{seat.slot} {pager.load_config(root)['slots'][seat.slot]['session']}"

    def once(key: str, send: Callable[[], object]) -> None:
        if key not in _briefed(root):
            send()
            pager._write_small(_briefed_file(root), json.dumps(sorted(_briefed(root) | {key})))

    once(who, lambda: pager.page(root, seat.slot, pager.OPERATOR_SLOT, brief(root, plan, seat), trust="human",
                                 operator_confirm=True))
    if cartridge:
        once(f"{who} document", lambda: pager_presets.send(root, cartridge, seat.slot))


class _NoNotice:
    """No window: a test, a caller that shows its own progress, or nothing left to open."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def show(self, state: str, title: str, text: str) -> None:
        pass


def _run_lock_file() -> Path:
    return Path(tempfile.gettempdir()) / "hive-chat-opener.lock"


@contextmanager
def _one_run() -> Iterator[None]:
    """One run at a time on this computer: there is one keyboard, whatever the project or the caller."""
    fd = os.open(_run_lock_file(), os.O_RDWR | os.O_CREAT)
    try:
        try:
            pager._acquire(fd, "the keyboard", 0)
        except pager.LockBusy:
            raise pager.PagerError("another team is being created: wait for it to finish, or press Esc to stop it") from None
        try:
            yield
        finally:
            pager._unlock(fd)
    finally:
        os.close(fd)


def start(root: Path, plan: Plan, opener: chat_opener.Opener, *, document: str | Path | None = None,
          report: Callable[[str], None] = print, timeout: float = JOIN_TIMEOUT_S,
          sleep: Callable[[float], None] = time.sleep,
          notice: Callable[[], org_notice.Notice] | None = None) -> dict:
    """Seat the plan, then for each seat not yet joined: open a chat and wait for it to join. Every joined seat is
    given its role and the document once, one you joined yourself included. Stops at the first chat that does
    not join. Running it again takes up where it stopped. `notice` makes the "Please wait" window (R143)."""
    with _one_run():
        if pager.load_config(root)["onboard"]["self_join"] == "off":
            raise pager.PagerError(f"self-join is off (onboard.self_join in {pager.CONFIG_NAME}): new chats could not "
                                   "join, so none are opened")
        waiting = [s for s in plan.seats if not _staffed(root, s.slot)]
        if waiting:
            opener.ready(root)  # before anything is written: no window, no team
        # the team's copy has its own name, so a cartridge of yours with the file's name is never written over
        cartridge = (pager_presets.add(root, document, f"org-{next(iter(plan.clusters))}", replace=True)
                     if document else None)
        seat_config(root, plan)
        pager_onboard.install_guides(root)
        pager_onboard.note_command(root)
        done, number = [], 0
        with (notice() if notice and waiting else _NoNotice()) as board:
            for seat in plan.seats:
                try:
                    if seat in waiting:
                        number += 1
                        title = "Please wait, almost complete" if number == len(waiting) else "Please wait"
                        report(f"{number}/{len(waiting)}: opening a chat for {seat.slot}")
                        board.show(org_notice.WORKING, title,
                                   f"Opening chat {number} of {len(waiting)} ({seat.slot}). Your keyboard and mouse "
                                   "are locked for a few seconds. Press Esc to stop.")
                        _forget(root, seat.slot)
                        opener.open_chat(root, kickoff(root, seat, opener.other_ide))
                        board.show(org_notice.WORKING, title,
                                   f"Waiting for {seat.slot} to join. The keyboard and mouse are unlocked: leave "
                                   "them alone unless the new chat asks for permission.")
                        left = timeout
                        while not joined(root, seat.slot):
                            if left <= 0:
                                raise pager.PagerError(f"{seat.slot} did not join within {int(timeout)} s: look at "
                                                       "the new chat (it may be asking permission), then press again")
                            opener.check_stop()
                            sleep(1)
                            left -= 1
                        done.append(seat.slot)
                        report(f"{number}/{len(waiting)}: {seat.slot} joined")
                    _brief_seat(root, plan, seat, cartridge)
                except pager.PagerError as exc:
                    report(str(exc))
                    board.show(org_notice.STOPPED, "Stopped", f"{exc}\n\n{org_notice.FREE}")
                    return {"ok": False, "joined": done, "stopped_at": seat.slot, "error": str(exc)}
            hint = str(opener.recipe.get("group_hint") or "").replace("{team}", next(iter(plan.clusters)))
            board.show(org_notice.DONE, "Complete", f"The team is ready. {org_notice.FREE}\n\n{hint}".rstrip())
        return {"ok": True, "joined": done, "stopped_at": None, "error": None}


def add_parser(sub) -> None:
    """`org plan|start` for the command line (R140)."""
    org = sub.add_parser("org", help="auto organization: seat a team and open a chat for each agent (R140)")
    actions = org.add_subparsers(dest="action", required=True)
    for action, text in (("plan", "show the seats and clusters; write nothing"),
                         ("start", "seat the team and open a chat per seat, by keyboard")):
        one = actions.add_parser(action, help=text)
        one.add_argument("--agents", type=int, required=True, help="agents in all, the orchestrator included")
        one.add_argument("--doc", help="Markdown file with the roles; also sent to every agent")
        one.add_argument("--name", help="the main cluster's name (default: the repo's folder name)")
        one.add_argument("--squads", type=int, default=0, help="small clusters to split the workers into")
        one.add_argument("--council", action="store_true", help="add a cluster of the orchestrator and named roles")
        if action == "start":
            one.add_argument("--ide", required=True, help="claude, vscode, cursor, zed, or one from openers.json")
            one.add_argument("--operator-confirm", action="store_true", help="the user said yes")


def command(root: Path, args) -> dict:
    roles, skipped = None, []
    if args.doc:
        try:
            roles = parse_roles(Path(args.doc).read_text(encoding="utf-8-sig"), skipped)
        except (OSError, UnicodeError) as exc:
            raise pager.PagerError(f"cannot read {args.doc}: {exc}") from exc
    plan = build_plan(args.agents, roles=roles or None, name=team_name(args.name, root, roles), squads=args.squads, council=args.council, root=root)
    if args.doc and not roles:
        plan.notes.append("the document has no table with Role and Job columns: the standard roles are used")
    if skipped:
        plan.notes.append("role rows not used: " + ", ".join(skipped))
    if kept := reused(root, plan):
        plan.notes.append(kept)
    shown = {"seats": [{"slot": s.slot, "name": s.name, "role": s.role, "clusters": s.clusters} for s in plan.seats],
             "clusters": plan.clusters, "notes": plan.notes}
    if args.action == "plan":
        return shown
    if not args.operator_confirm or pager.unattended():
        raise pager.PagerError("permission needed: `org start` types into the person's editor and opens chats on "
                               "their account. Ask them, and only after their yes add --operator-confirm")
    result = start(root, plan, chat_opener.Opener(args.ide), document=args.doc, notice=org_notice.Notice,
                   report=lambda line: print(line, file=sys.stderr, flush=True))
    if not result["ok"]:
        raise pager.PagerError(result["error"])
    return {**shown, **result}
