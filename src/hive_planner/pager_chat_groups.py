"""Groups for the chat list in pager Messages (R141): chats fall into headings on their own, and the person can
fold them, rename them, make their own and move chats between them. Only the list is arranged: no message or
chat is removed."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from hive_planner import pager

QUIET_AFTER = dt.timedelta(hours=24)  # with nothing waiting, a chat this old is filed under Quiet
NAME_LIMIT = 40
QUIET = "auto:quiet"
AUTO = {"auto:clusters": "Clusters", "auto:direct": "Direct chats", "auto:between": "Between agents",
        "auto:other": "Nests and alerts", QUIET: "Quiet"}
MINE = "my:"  # the id of a group the person made is this and the name it was made with


def _file(root: Path) -> Path:
    return pager.store_paths(root)["store"] / "messages-groups.json"


def stamp(root: Path) -> int:
    """Changes when the groups do, so another window on the same project redraws."""
    try:
        return _file(root).stat().st_mtime_ns
    except OSError:
        return 0


def load(root: Path) -> dict:
    """What the person chose: `custom` group ids in the order made, `moves` chat -> group, `names` group ->
    new name, `folded` group -> bool."""
    try:
        data = json.loads(_file(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    custom = data.get("custom")
    out = {"custom": [g for g in custom if isinstance(g, str) and g.startswith(MINE) and g != MINE]
           if isinstance(custom, list) else []}
    for field, kind in (("moves", str), ("names", str), ("folded", bool)):
        value = data.get(field)
        out[field] = {k: v for k, v in value.items() if isinstance(v, kind)} if isinstance(value, dict) else {}
    return out


def _change(root: Path, edit) -> None:
    with pager._slot_lock(root, "_chat"):
        state = load(root)
        edit(state)
        pager.ensure_store(root)
        pager._write_small(_file(root), json.dumps(state))


def title(state: dict, group: str) -> str:
    return state["names"].get(group) or AUTO.get(group) or group[len(MINE):]


def all_groups(state: dict) -> list[str]:
    """Every group there is to move a chat into, in the order the list shows them."""
    return state["custom"] + list(AUTO)


def _quiet(conv: dict, now: dt.datetime) -> bool:
    if conv["waiting"] or conv["last_ts"] is None:  # a new cluster with nothing said yet must be findable
        return False
    try:
        return now - dt.datetime.fromisoformat(conv["last_ts"].replace("Z", "+00:00")) > QUIET_AFTER
    except (AttributeError, TypeError, ValueError):
        return False  # a time that cannot be read hides nothing


def group_of(state: dict, conv: dict, now: dt.datetime) -> str:
    moved = state["moves"].get(conv["key"])
    if moved in AUTO or moved in state["custom"]:
        return moved
    if _quiet(conv, now):
        return QUIET
    if conv["kind"] == "cluster":
        return "auto:clusters"
    if conv["kind"] == "dm":
        # a chat with the person can be written in (or its agent has left); two agents' own chat has two members
        return "auto:between" if len(conv["members"]) > 1 else "auto:direct"
    return "auto:other"


def arrange(state: dict, convs: list[dict], now: dt.datetime | None = None) -> list[dict]:
    """The list as headings with their chats, keeping the order the chats came in. A heading with no chat is
    left out, unless the person made it."""
    now = now or dt.datetime.now(dt.timezone.utc)
    held: dict[str, list[dict]] = {g: [] for g in all_groups(state)}
    for conv in convs:
        held[group_of(state, conv, now)].append(conv)
    return [{"id": g, "title": title(state, g), "chats": chats,
             "folded": state["folded"].get(g, g == QUIET),
             "waiting": sum(c["waiting"] for c in chats)}
            for g, chats in held.items() if chats or g.startswith(MINE)]


def _clean(name: str) -> str:
    name = " ".join(name.split())[:NAME_LIMIT]
    if not name:
        raise pager.PagerError("a group needs a name")
    return name


def _named(state: dict, name: str) -> str | None:
    return next((g for g in all_groups(state) if title(state, g).casefold() == name.casefold()), None)


def move(root: Path, key: str, group: str | None) -> None:
    """Put a chat in a group; None lets it be filed on its own again."""
    def edit(state):
        state["moves"].pop(key, None)
        if group is not None:
            state["moves"][key] = group

    _change(root, edit)


def create(root: Path, name: str, key: str) -> None:
    """A new group holding this chat. A name already on a group means that group."""
    name = _clean(name)

    def edit(state):
        group = _named(state, name)
        if group is None:
            group, n = MINE + name, 2
            while group in state["custom"]:  # a renamed group still holds the id made from its first name
                group, n = f"{MINE}{name} {n}", n + 1
            state["custom"].append(group)
            state["names"][group] = name
        state["moves"][key] = group

    _change(root, edit)


def rename(root: Path, group: str, name: str) -> None:
    name = _clean(name)

    def edit(state):
        if _named(state, name) not in (None, group):
            raise pager.PagerError(f"there is already a group called {name!r}")
        state["names"][group] = name

    _change(root, edit)


def delete(root: Path, group: str) -> None:
    """Take away a group the person made; its chats are filed on their own again."""
    def edit(state):
        state["custom"] = [g for g in state["custom"] if g != group]
        state["names"].pop(group, None)
        state["folded"].pop(group, None)
        state["moves"] = {k: g for k, g in state["moves"].items() if g != group}

    _change(root, edit)


def fold(root: Path, group: str, folded: bool) -> None:
    _change(root, lambda state: state["folded"].__setitem__(group, folded))
