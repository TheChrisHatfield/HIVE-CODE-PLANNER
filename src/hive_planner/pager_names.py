"""Random personal names for the auto organization's seats.

Names are made up fresh each time from syllables, so two repos, or two runs, do not hand out the same ones.
A name is never one that a current agent in the config already has, and never one recently handed out: that
is kept in a small log, `.hive/pager/names.json`. The log is pruned each time it is written: names a current
agent still holds stay, the rest are cut to the newest `KEEP_RECENT`.
"""

from __future__ import annotations

import json
import os
import random
import re
from pathlib import Path

LOG_NAME = "names.json"
KEEP_RECENT = 60  # names no longer held by an agent that the log still remembers
_VALID = re.compile(r"[a-z][a-z0-9_-]{0,23}")
_START = ("b", "br", "c", "d", "f", "g", "h", "j", "k", "l", "m", "n", "p", "r", "s", "t", "v", "w", "z", "")
_VOWEL = ("a", "e", "i", "o", "u", "a", "e", "i", "o", "ia", "ou")
_END = ("l", "n", "r", "s", "x", "m", "k", "d", "", "")
# made-up names must never spell something rude: any name holding one of these is dropped
_BLOCKED = ("sex", "anus", "tit", "ass", "dick", "cock", "fag", "nig", "fuk", "shit", "piss", "cunt", "rape", "slut",
            "whor", "dam", "hell", "gay", "kkk", "nazi", "penis", "vag", "cum", "poo", "fart", "butt", "boob", "dyke",
            "twat", "wank", "crap", "damn", "puss", "pimp", "porn", "nut", "bitch", "bastard", "cok", "dik")
_MID = ("l", "n", "r", "m", "v", "t", "d", "z", "s", "k", "b", "p")


def _word(rng: random.Random) -> str:
    syllables = rng.choice((2, 2, 2, 3))
    parts = [rng.choice(_START), rng.choice(_VOWEL)]
    for _ in range(syllables - 1):
        parts += [rng.choice(_MID), rng.choice(_VOWEL)]
    parts.append(rng.choice(_END))
    return "".join(parts)


def generate(count: int, avoid: set[str] | frozenset[str] = frozenset(), rng: random.Random | None = None) -> list[str]:
    """`count` different random names, none in `avoid`. Each is 4 to 8 letters, a to z only."""
    rng = rng or random.SystemRandom()
    taken = {a.lower() for a in avoid}
    names: list[str] = []
    for _ in range(count * 200 + 200):
        if len(names) >= count:
            break
        word = _word(rng)
        if (4 <= len(word) <= 8 and word not in taken and _VALID.fullmatch(word)
                and not any(b in word for b in _BLOCKED)):
            taken.add(word)
            names.append(word)
    return names


def _path(root: Path) -> Path:
    return Path(root) / ".hive" / "pager" / LOG_NAME


def recent(root: Path | None) -> list[str]:
    """The names handed out before, oldest first; a missing or damaged log is an empty one."""
    if root is None:
        return []
    try:
        data = json.loads(_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [n for n in data if isinstance(n, str)] if isinstance(data, list) else []


def current(config: dict | None) -> set[str]:
    """Every alias the config's agents have now, and the slot and cluster names."""
    if not config:
        return set()
    held = set(config.get("_names", ())) | set(config.get("clusters", ()))
    for slot in config.get("slots", {}).values():
        held.update(a.lower() for a in slot.get("aliases", ()) if isinstance(a, str))
    return held


def avoided(root: Path | None, config: dict | None) -> set[str]:
    """What a new name must not be: the current agents' names and the log."""
    return current(config) | set(recent(root))


def record(root: Path, names: list[str], config: dict | None) -> None:
    """Add `names` to the log and prune it. Names a current agent holds always stay; the others are cut to the
    newest `KEEP_RECENT`. A log that cannot be written is skipped: the names only become less unique."""
    held = current(config)
    log = [n for n in recent(root) if n not in names] + [n for n in names if n]
    kept_held = [n for n in log if n in held]
    others = [n for n in log if n not in held][-KEEP_RECENT:]
    keep = set(kept_held) | set(others)
    pruned = [n for n in log if n in keep]
    scratch = None
    try:
        path = _path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        scratch.write_text(json.dumps(pruned, indent=1) + "\n", encoding="utf-8")
        os.replace(scratch, path)
    except OSError:
        if scratch is not None:
            scratch.unlink(missing_ok=True)
