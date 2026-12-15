"""Ping the orchestrator on a set interval so it wakes and runs its next pass (spec pager_system, R142, R146).

A timer and nothing else: no model decides what is sent. One setup page tells the orchestrator what the ping
means, then every interval it gets a page whose body is a single dot. A cluster is pinged through its gateway,
looked up again on each beat, so reassigning the gateway moves the pings.

Two ways to run it, both through `run`:
- the command line (`scripts/pager_pulse.py`, or `python -m hive_planner.pager_pulse`): Ctrl+C stops it;
- the launcher's `Orchestrator ping` block, which runs it on a thread (`Runner`).

Either way the pings are sent as the person, so a chat may not start it. Stopping withdraws the open ping.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import signal
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from hive_planner import pager

DOT = "."
TASK = "orchestrate"  # shows on the ping's card, and is how the timer knows its own pings
SETUP = "pulse-setup"
MIN_EVERY_S = 120  # half the default wake limit (10 per 10 minutes a slot), so teammates' pages still wake it
MAX_EVERY_S = 86400
RESEND_AFTER = 3  # beats an unread ping may wait before it is replaced by a fresh one
BRIEF = (
    "Pulse on, every {every}. From now on a page from me with task=orchestrate and the body '.' is your timer. "
    "On each one, do one orchestration pass: read what your cluster sent, check who is idle or stuck, and page "
    "whoever needs direction. Then ack it and end your turn to wait for the next. Do not reply to a '.'."
)
CHOICE_FILE = "pulse.json"  # the launcher's last choice, in the pager store
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600}
LINES_KEPT = 6
SLICE_S = 1.0  # how long a wait goes before it looks at the stop flag: Windows does not cut a sleep short for a signal


def parse_every(text: str) -> int:
    """An interval such as 90s, 5m or 2h, in seconds. Refused outside MIN_EVERY_S..MAX_EVERY_S."""
    match = re.fullmatch(r"(\d+)([smh]?)", text.strip().lower())
    if not match:
        raise pager.PagerError(f"not an interval: {text!r} (examples: 5m, 30m, 2h)")
    try:
        value = int(match[1]) * _UNITS[match[2]]
    except ValueError as exc:  # a run of digits too long to read
        raise pager.PagerError(f"not an interval: {text[:20]!r}... (examples: 5m, 30m, 2h)") from exc
    if not MIN_EVERY_S <= value <= MAX_EVERY_S:
        raise pager.PagerError(f"the interval must be from {MIN_EVERY_S}s to {MAX_EVERY_S}s (24h)")
    return value


def every_text(value: int) -> str:
    """An interval as a person writes it: 900 -> 15m."""
    for size, unit in ((3600, "h"), (60, "m")):
        if value % size == 0:
            return f"{value // size}{unit}"
    return f"{value}s"


def seconds(text: str) -> int:
    try:
        return parse_every(text)
    except pager.PagerError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def count(text: str) -> int:
    if not text.isdigit():
        raise argparse.ArgumentTypeError(f"not a count: {text!r} (0 means never stop)")
    return int(text)


def target(root: Path, to: str | None, cluster: str | None) -> str:
    """The slot to ping now."""
    config = pager.load_config(root)
    if to:
        if to in config["clusters"] and to not in config["_names"]:
            raise pager.PagerError(f"{to!r} is a cluster: use --cluster {to}")
        slot = pager.resolve_slot(config, to)
        if slot in pager.RESERVED:
            raise pager.PagerError(f"{slot!r} is not an agent; name the orchestrator's slot")
        return slot
    body = config["clusters"].get(cluster)
    if body is None:
        raise pager.PagerError(f"no cluster named {cluster!r}")
    if not body["gateway"]:
        raise pager.PagerError(f"cluster {cluster!r} has no gateway (its orchestrator). Set one with: "
                               f"cluster set {cluster} --gateway <slot>")
    return pager.resolve_slot(config, body["gateway"])


def open_pages(root: Path, slot: str, task: str) -> list[dict]:
    """The timer's pages of one kind that the slot has not acked."""
    records, _ = pager.read_slot(pager.slot_mailbox(root, slot))
    return [r for r in pager.latest_states(records).values()
            if r["from"] == pager.OPERATOR_SLOT and r.get("task") == task and not r.get("from_nest")
            and r["status"] not in ("acked", "cancelled")]


def withdraw(root: Path, pages: list[dict]) -> None:
    for rec in pages:
        try:
            pager.cancel(root, rec["id"])
        except pager.PagerError:
            pass  # acked or changed since it was read; anything still open goes on the next beat


def beat(root: Path, slot: str, every: int, skipped: int) -> tuple[str, int]:
    """One interval: send a dot unless one is still waiting to be read. Returns (what happened, beats skipped)."""
    mine = open_pages(root, slot, TASK)
    cursor = pager.read_cursor(root, slot)
    never_read = any(r["status"] not in ("queued", "escalated") and pager._unread(r, cursor) for r in mine)
    waiting = never_read or any(r["status"] == "queued" for r in mine)  # queued: held by a wake limit
    if waiting and skipped < RESEND_AFTER:
        return "skipped: the last ping is not read yet", skipped + 1
    withdraw(root, mine)  # at most one open ping: an old one is never re-paged or left to fill the mailbox
    sent = send(root, slot, DOT, TASK, every)
    held = " (held by the wake limit)" if sent["status"] == "queued" else ""
    unread = "; the last one was never read, so check that the chat is open" if never_read else ""
    return f"sent seq={sent['seq']}{held}{unread}", 0


def send(root: Path, slot: str, body: str, task: str, every: int) -> dict:
    # ack_within is a whole beat past the point where the timer replaces the ping: no daemon re-page first
    return pager.page(root, slot, pager.OPERATOR_SLOT, body, task=task, trust="human", operator_confirm=True,
                      ack_within=every * (RESEND_AFTER + 2))


def brief(root: Path, slot: str, every: int) -> None:
    withdraw(root, open_pages(root, slot, SETUP))  # one setup page, however often the timer is restarted
    send(root, slot, BRIEF.format(every=every_text(every)), SETUP, every)


def stamped(text: str) -> str:
    return f"{dt.datetime.now():%H:%M:%S}  {text}"


def say(text: str) -> None:
    print(stamped(text), flush=True)


def _pause(stop: threading.Event, seconds: float) -> bool:
    """Wait `seconds` in slices. True when `stop` was set before the time was up."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if stop.wait(min(left, SLICE_S)):
            return True
    return False


def run(root: Path, *, to: str | None = None, cluster: str | None = None, every: int = 300, count: int = 0,
        send_brief: bool = True, say: Callable[[str], None] = say, stop: threading.Event | None = None) -> None:
    """Ping until `count` intervals have passed (0: never), `stop` is set, or Ctrl+C. A stop withdraws the open
    ping; reaching `count` leaves the last one for the orchestrator to answer. A target that cannot be pinged
    at the start raises PagerError."""
    slot = target(root, to, cluster)
    config = pager.load_config(root)
    budget = config["timing"]["daily_wake_budget"]
    say(f"pinging {slot} every {every_text(every)}")
    if 600 // every >= config["timing"]["wake_rate"]:
        say("warning: the pings alone reach the wake limit per 10 minutes, so other pages to it will wait")
    if budget and 86400 // every > budget:
        say(f"warning: at this rate the pings alone use the project's {budget} daily wakes in about "
            f"{budget * every / 3600:.1f}h; after that every page is held until the next day (UTC)")
    if config["closed_chats"]["wake"]:
        say("warning: 'wake closed chats' is on, so with the chat closed each ping runs it in the background")
    told = None  # who has had the setup page: (slot, its chat)

    def announce() -> None:
        nonlocal told
        current = pager.load_config(root)
        who = (slot, current["slots"].get(slot, {}).get("session"))
        if who == told:
            return
        if not pager._wakes(current, slot):  # at the start, or a chat that left mid-run
            say(f"warning: nothing wakes {slot}; have that chat join the pager first")
        if send_brief:  # a new gateway, or a new chat in the same slot
            brief(root, slot, every)
            say(f"setup page sent to {slot}")
        told = who

    stop = stop or threading.Event()

    beats = skipped = 0
    stopped = False
    try:
        try:
            announce()
        except (pager.PagerError, OSError, ValueError, KeyError, TypeError) as exc:  # tried again each beat
            say(f"setup page not sent: {exc}")
        while not count or beats < count:
            if _pause(stop, every):
                stopped = True
                break
            beats += 1
            try:
                now = target(root, to, cluster)
                if now != slot:
                    withdraw(root, open_pages(root, slot, TASK) + open_pages(root, slot, SETUP))
                    slot, skipped = now, 0
                announce()
                outcome, skipped = beat(root, slot, every, skipped)
                say(f"{slot}: {outcome}")
            # the last three: a hand-edited mailbox field. One bad beat does not end the timer
            except (pager.PagerError, OSError, ValueError, KeyError, TypeError) as exc:
                say(f"not sent: {exc}")
    except KeyboardInterrupt:
        stopped = True
    if stopped:
        withdraw(root, open_pages(root, slot, TASK) + open_pages(root, slot, SETUP))
        left = len(open_pages(root, slot, TASK) + open_pages(root, slot, SETUP))
        say(f"stopped; {left} page(s) could not be withdrawn" if left else "stopped; nothing left open")


class Runner:
    """The timer on a thread, for the launcher. One run at a time; its last lines are kept for the card."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # the kept lines
        self._start_lock = threading.Lock()  # one start at a time: two presses must not make two timers
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lines: collections.deque[str] = collections.deque(maxlen=LINES_KEPT)
        self.root: Path | None = None
        self.every = 0

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def _say(self, text: str) -> None:
        with self._lock:
            self._lines.append(stamped(text))

    def start(self, root: Path, *, to: str | None = None, cluster: str | None = None, every: int) -> str:
        """Begin pinging. A target that cannot be pinged is refused here, not on the thread. Returns the slot."""
        with self._start_lock:
            return self._start(root, to, cluster, every)

    def _start(self, root: Path, to: str | None, cluster: str | None, every: int) -> str:
        if self.running:
            raise pager.PagerError("the ping is already running; stop it first")
        if pager.bound_slot():
            raise pager.PagerError("this program was started from an agent's chat (HIVE_PAGER_SLOT is set), "
                                   "so it cannot send as you; start it from your own terminal or the desktop")
        if not MIN_EVERY_S <= every <= MAX_EVERY_S:
            raise pager.PagerError(f"the interval must be from {MIN_EVERY_S}s to {MAX_EVERY_S}s (24h)")
        slot = target(root, to, cluster)
        stop = self._stop = threading.Event()
        with self._lock:
            self._lines.clear()
        self.root, self.every = root, every

        def work() -> None:
            try:
                run(root, to=to, cluster=cluster, every=every, say=self._say, stop=stop)
            except Exception as exc:  # noqa: BLE001 - shown on the card; a thread has nowhere to raise to
                self._say(f"stopped by an error: {exc}")

        self._thread = threading.Thread(target=work, name="pager-pulse", daemon=True)
        self._thread.start()
        return slot

    def stop(self, wait: bool = False) -> None:
        self._stop.set()
        thread = self._thread
        if wait and thread is not None and thread.is_alive():
            thread.join(10)  # the last withdraw may be waiting on a mailbox lock


def save_choice(root: Path, choice: dict) -> None:
    store = pager.ensure_store(root)["store"]
    pager._write_small(store / CHOICE_FILE, json.dumps(choice))


def load_choice(root: Path) -> dict:
    try:
        data = json.loads((pager.store_paths(root)["store"] / CHOICE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ping the orchestrator on a set interval. Ctrl+C stops it.")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--to", help="the orchestrator's slot name or agent id")
    who.add_argument("--cluster", help="ping this cluster's gateway")
    parser.add_argument("--every", type=seconds, default=300, help="interval such as 150s, 5m, 2h (default 5m)")
    parser.add_argument("--count", type=count, default=0, help="stop after this many intervals (default: never)")
    parser.add_argument("--no-brief", action="store_true", help="do not send the setup page first")
    parser.add_argument("--root", type=Path, help="project folder (default: found from the current folder)")
    args = parser.parse_args(argv)
    pager._utf8_output()  # a redirected Windows console cannot print every character in an error

    if pager.chat_session():
        print("refused: run this from your own terminal, not from inside an agent chat", file=sys.stderr)
        return 1
    if pager.bound_slot():
        print("refused: this terminal has HIVE_PAGER_SLOT set, so it cannot send as you; clear it", file=sys.stderr)
        return 1
    stop = threading.Event()
    for name in ("SIGBREAK", "SIGTERM"):  # Ctrl+Break and a polite kill stop it as Ctrl+C does, and withdraw
        if (number := getattr(signal, name, None)) is not None:
            signal.signal(number, lambda *_unused: stop.set())
    root = None
    try:
        root = (args.root or pager.discover_root(Path.cwd())).resolve()
        run(root, to=args.to, cluster=args.cluster, every=args.every, count=args.count,
            send_brief=not args.no_brief, stop=stop)
    except (pager.PagerError, OSError) as exc:
        print(f"error: {exc}" + (f" (project: {root})" if root else ""), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
