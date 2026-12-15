"""R141: groups in the Messages chat list."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from hive_planner import pager, pager_chat_groups as groups

NOW = dt.datetime(2026, 1, 10, 12, tzinfo=dt.timezone.utc)


def _conv(key: str, kind: str, *, hours: float | None = 1, waiting: int = 0, members=("a",)) -> dict:
    last = None if hours is None else (NOW - dt.timedelta(hours=hours)).isoformat()
    return {"key": key, "kind": kind, "last_ts": last, "waiting": waiting, "members": list(members)}


CONVS = [_conv("cluster:core", "cluster"), _conv("dm:dev|operator", "dm"),
         _conv("dm:dev|qa", "dm", members=("dev", "qa")), _conv("alerts", "alerts"),
         _conv("cluster:old", "cluster", hours=48), _conv("dm:operator|qa", "dm", hours=48, waiting=2),
         _conv("cluster:new", "cluster", hours=None)]


def _layout(root: Path) -> dict[str, list[str]]:
    return {g["title"]: [c["key"] for c in g["chats"]] for g in groups.arrange(groups.load(root), CONVS, NOW)}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / pager.CONFIG_NAME).write_text("[slots.dev]\n", encoding="utf-8")
    return tmp_path


def test_chats_group_themselves_and_quiet_ones_start_folded(root) -> None:
    assert _layout(root) == {"Clusters": ["cluster:core", "cluster:new"], "Direct chats": ["dm:dev|operator", "dm:operator|qa"],
                             "Between agents": ["dm:dev|qa"], "Nests and alerts": ["alerts"],
                             "Quiet": ["cluster:old"]}
    shown = groups.arrange(groups.load(root), CONVS, NOW)
    assert [g["title"] for g in shown if g["folded"]] == ["Quiet"]
    assert next(g for g in shown if g["title"] == "Direct chats")["waiting"] == 2


def test_your_own_group_holds_what_you_move_into_it(root) -> None:
    groups.create(root, "  Release   work ", "cluster:core")
    groups.create(root, "release work", "cluster:old")
    assert list(_layout(root))[0] == "Release work" and _layout(root)["Release work"] == ["cluster:core", "cluster:old"]
    groups.move(root, "cluster:old", None)
    assert "cluster:old" in _layout(root)["Quiet"]
    groups.move(root, "cluster:core", groups.QUIET)
    assert _layout(root)["Release work"] == [] and "cluster:core" in _layout(root)["Quiet"]


def test_renaming_and_deleting_groups(root) -> None:
    groups.rename(root, "auto:clusters", "Squads")
    groups.create(root, "A", "alerts")
    with pytest.raises(pager.PagerError):
        groups.rename(root, "my:A", "squads")
    groups.rename(root, "my:A", "B")
    groups.create(root, "A", "dm:dev|qa")  # the old name is free again, and makes a second group
    assert _layout(root)["B"] == ["alerts"] and _layout(root)["A"] == ["dm:dev|qa"]
    groups.delete(root, "my:A 2")
    assert "Squads" in _layout(root) and "A" not in _layout(root)
    assert _layout(root)["Between agents"] == ["dm:dev|qa"]


def test_a_damaged_file_is_read_as_no_choices(root) -> None:
    pager.ensure_store(root)
    path = pager.store_paths(root)["store"] / "messages-groups.json"
    for text in ("{", "[]", '{"custom": 3, "moves": [], "folded": {"auto:quiet": "x"}}'):
        path.write_text(text, encoding="utf-8")
        assert groups.load(root) == {"custom": [], "moves": {}, "names": {}, "folded": {}}
