"""R125-R128: wake only the current holder, free and remove slots, clear chats, hop limit and the person."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pytest

from hive_planner import pager, pager_chat as chat, pager_clusters as clusters, pager_listen, pager_onboard


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("HIVE_PAGER_SLOT", raising=False)
    monkeypatch.delenv("HIVE_PAGER_SESSION", raising=False)
    (tmp_path / pager.CONFIG_NAME).write_text(
        '[slots.a]\nsession = "s-a"\n\n[slots.b]\nsession = "s-b"\n\n[slots.gone]\n\n'
        '[clusters.core]\nmembers = ["a", "b", "gone"]\ngateway = "gone"\n', encoding="utf-8")
    return tmp_path


def _listen(root: Path, slot: str, session: str, during=None, seconds: float = 3.0) -> int:
    """Run a listener; `during` runs once, after it has started waiting."""
    pending = [during] if during else []

    def clock() -> float:
        if pending and (root / ".hive" / "pager" / f"listen-{slot}.beat").exists():
            pending.pop()()
        return time.monotonic()

    return pager_listen.listen(root, slot, session, seconds=seconds, out=io.StringIO(), poll=0.01, clock=clock)


def test_a_chat_that_left_is_not_woken(repo: Path):
    def leave_then_page() -> None:
        pager_onboard.leave(repo, "s-a")
        pager.page(repo, "a", "b", "for whoever holds a")

    assert _listen(repo, "a", "s-a", leave_then_page) == 0


def test_a_chat_that_was_taken_over_is_not_woken_and_the_new_one_is(repo: Path):
    def take_over_then_page() -> None:
        pager_onboard.join(repo, "a", "s-new", force=True)
        pager.page(repo, "a", "b", "for the new holder")

    assert _listen(repo, "a", "s-a", take_over_then_page) == 0
    assert _listen(repo, "a", "s-new") == 2


def test_a_new_holder_is_woken_for_mail_the_old_chat_never_took(repo: Path):
    pager.page(repo, "a", "b", "unread")
    assert _listen(repo, "a", "s-a") == 2
    pager_onboard.join(repo, "a", "s-new", force=True)
    assert _listen(repo, "a", "s-new") == 2


def test_a_shell_with_an_old_slot_follows_its_chat_or_is_refused(repo: Path, monkeypatch):
    monkeypatch.setenv("HIVE_PAGER_SLOT", "a")
    monkeypatch.setenv("HIVE_PAGER_SESSION", "s-a")
    pager_onboard.join(repo, "c", "s-a", force=True)
    assert pager.bound_slot(repo) == "c"
    pager_onboard.join(repo, "a", "s-other")
    pager_onboard.leave(repo, "s-a")
    with pytest.raises(pager.PagerError, match="another chat"):
        pager.bound_slot(repo)


def test_free_slot_keeps_the_name_and_mail(repo: Path):
    pager.page(repo, "a", "b", "keep me")
    with pytest.raises(pager.PagerError, match="permission"):
        pager_onboard.free_slot(repo, "a")
    assert pager_onboard.free_slot(repo, "a", operator_confirm=True) == {"freed": "a"}
    assert pager.load_config(repo)["slots"]["a"]["session"] is None
    assert pager.unread_count(repo, "a") == 1


def test_remove_slot_takes_it_out_of_clusters_and_cancels_its_pages(repo: Path):
    page = pager.page(repo, "gone", "a", "nobody reads this")
    waiting = pager.page(repo, "b", "a", "after that", after=page["id"])
    with pytest.raises(pager.PagerError, match="permission"):
        pager_onboard.remove_slot(repo, "gone")
    out = pager_onboard.remove_slot(repo, "gone", operator_confirm=True)
    assert out == {"removed": "gone", "cancelled": [page["id"]]}
    config = pager.load_config(repo)
    assert "gone" not in config["slots"]
    assert config["clusters"]["core"]["members"] == ["a", "b"] and config["clusters"]["core"]["gateway"] is None
    assert not config["clusters"]["core"]["dangling"]
    assert not pager.slot_mailbox(repo, "gone").exists()
    assert pager.read_open(repo, "b")[0]["id"] == waiting["id"] and pager.read_open(repo, "b")[0]["status"] == "blocked"
    assert [r["to"] for r in clusters.page_cluster(repo, "core", "a", "hi")["records"]] == ["b"]


def test_remove_slot_refuses_a_running_chat_and_the_pagers_own_slots(repo: Path, monkeypatch):
    monkeypatch.setattr(pager, "session_live", lambda session, sessions_dir=None: True)
    with pytest.raises(pager.PagerError, match="running"):
        pager_onboard.remove_slot(repo, "a", operator_confirm=True)
    with pytest.raises(pager.PagerError, match="own"):
        pager_onboard.remove_slot(repo, "operator", operator_confirm=True)
    assert pager_onboard.remove_slot(repo, "a", operator_confirm=True, force=True)["removed"] == "a"


def test_remove_slot_in_a_seal_and_from_the_command_line(repo: Path):
    assert pager.main(["--root", str(repo), "slot", "remove", "gone"]) == pager.EXIT_REFUSED
    assert pager.main(["--root", str(repo), "slot", "remove", "gone", "--operator-confirm"]) == pager.EXIT_OK
    assert pager.main(["--root", str(repo), "slot", "free", "a", "--operator-confirm"]) == pager.EXIT_OK


def test_clearing_one_chat_hides_it_until_something_new_arrives(repo: Path):
    chat.send(repo, "new:a", "old news")
    chat.send(repo, "new:b", "stays")
    pager.page(repo, "operator", "a", "old answer")
    assert chat.clear(repo, chat.dm_key("a"))["cleared"] == 2
    keys = [c["key"] for c in chat.conversations(repo)]
    assert chat.dm_key("a") not in keys and chat.dm_key("b") in keys
    assert chat.conversation(repo, chat.dm_key("a"))["messages"] == []
    assert pager.read_open(repo, "operator") == []
    pager.page(repo, "operator", "a", "fresh")
    assert [m["body"] for m in chat.conversation(repo, chat.dm_key("a"))["messages"]] == ["fresh"]
    assert len(pager.read_open(repo, "a")) == 1  # clearing the window takes nothing out of an agent's mailbox


def test_clearing_everything_keeps_the_clusters_listed(repo: Path):
    chat.send(repo, "cluster:core", "hello")
    pager._escalate(repo, "something needs you")
    before = chat.signature(repo)
    chat.clear(repo)
    assert [(c["key"], c["count"]) for c in chat.conversations(repo)] == [("cluster:core", 0)]
    assert chat.signature(repo) != before


def test_the_hop_limit_never_refuses_answers_to_the_person(repo: Path):
    with (repo / pager.CONFIG_NAME).open("a", encoding="utf-8") as fh:
        fh.write("\n[timing]\nhop_limit = 3\n")
    first = chat.send(repo, "cluster:core", "coordinate")["records"][0]
    for n in range(6):
        pager.page(repo, "operator", "a", f"answer {n}", reply_to=first["id"])
    peer = pager.page(repo, "b", "a", "agents still have room", thread=first["thread"])
    pager.page(repo, "a", "b", "and again", reply_to=peer["id"])
    pager.page(repo, "b", "a", "third and last", thread=first["thread"])
    with pytest.raises(pager.PagerError, match="hop limit"):  # the loop guard between agents still holds
        pager.page(repo, "b", "a", "one too many", thread=first["thread"])


def test_the_persons_group_send_is_not_refused_on_a_spent_thread(repo: Path):
    with (repo / pager.CONFIG_NAME).open("a", encoding="utf-8") as fh:
        fh.write("\n[timing]\nhop_limit = 2\n")
    start = pager.page(repo, "b", "a", "one")
    pager.page(repo, "a", "b", "two", reply_to=start["id"])
    out = clusters.page_cluster(repo, "core", "operator", "stop", thread=start["thread"], trust="human",
                                operator_confirm=True)
    assert out["records"] and not out["skipped"]


def test_a_message_from_the_person_restarts_the_count(repo: Path):
    with (repo / pager.CONFIG_NAME).open("a", encoding="utf-8") as fh:
        fh.write("\n[timing]\nhop_limit = 2\n")
    start = pager.page(repo, "b", "a", "one")
    pager.page(repo, "a", "b", "two", reply_to=start["id"])
    pager.page(repo, "a", "operator", "carry on", thread=start["thread"], trust="human", operator_confirm=True)
    assert pager.page(repo, "b", "a", "three", thread=start["thread"])["status"] == "pending"


def test_a_chat_sends_only_under_its_own_name(repo: Path, monkeypatch, capsys):
    def send(sender: str) -> int:
        return pager.main(["--root", str(repo), "page", "b", "--from", sender, "--body", "hi"])

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-a")
    assert send("a") == pager.EXIT_OK
    for other in ("b", "gone", "operator"):
        assert send(other) == pager.EXIT_REFUSED
        assert "use --from a" in capsys.readouterr().err
    assert pager.main(["--root", str(repo), "page", "core", "--from", "b", "--body", "hi"]) == pager.EXIT_REFUSED
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-stranger")
    assert send("a") == pager.EXIT_REFUSED
    assert "join first" in capsys.readouterr().err
    assert [r["from"] for r in pager.read_open(repo, "b")] == ["a"]  # refusals wrote nothing
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert send("gone") == pager.EXIT_OK  # a person's own terminal
    assert chat.send(repo, "new:a", "from the person")["records"]


def test_the_mcp_send_takes_only_the_callers_name(repo: Path, monkeypatch):
    from hive_planner import mcp_server

    def send(sender: str, **more) -> dict:
        return mcp_server._tool_pager_page({"root": str(repo), "to": "b", "from": sender, "body": "hi", **more})

    assert send("a", session="s-a")["ok"]
    assert not send("gone", session="s-a")["ok"]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-a")
    assert send("a")["ok"] and not send("gone")["ok"]


def test_a_chat_that_joined_by_id_and_left_can_join_under_a_name(repo: Path):
    ident = pager.agent_id("s-new")
    assert pager_onboard.join(repo, None, "s-new")["slot"] == ident
    pager_onboard.leave(repo, "s-new")
    assert pager_onboard.join(repo, "builder", "s-new")["slot"] == "builder"
    assert pager_onboard.bound_slot_for(pager.load_config(repo), "s-new") == "builder"
    assert pager.resolve_slot(pager.load_config(repo), ident) == ident  # the leftover keeps its name and mail


def test_a_chat_can_move_from_its_id_slot_to_a_name(repo: Path):
    pager_onboard.join(repo, None, "s-new")
    assert pager_onboard.join(repo, "builder", "s-new", force=True)["moved_from"] == [pager.agent_id("s-new")]


def test_the_picked_hex_and_line_are_marked(repo: Path):
    import tkinter as tk

    from hive_planner.launcher import pager_panel as pp

    app = tk.Tk()
    try:
        canvas = tk.Canvas(app)
        member = {"name": "a", "kind": "slot", "active": True, "gateway": False, "unread": 0}
        for picked, colour in ((False, pp.COLORS["primary"]), (True, pp.PICKED_ACTIVE)):
            canvas.delete("all")
            pp.draw_member(canvas, 50, 50, 20, member, "", picked)
            assert canvas.itemcget(canvas.find_all()[0], "fill") == colour
    finally:
        app.destroy()
    snap = {"agents": [{"slot": "a", "active": True}]}
    assert pp.picked_note(snap, "a", "core") == "Selected: a (active)  ·  cluster core"


def test_the_messages_window_keeps_its_system_buttons(repo: Path):
    import tkinter as tk

    from hive_planner.launcher import messages_window as mw

    app = tk.Tk()
    try:
        window = mw.MessagesWindow(app, lambda: repo)
        app.update()
        assert not window.win.transient() and window.win.resizable() == (True, True)
    finally:
        app.destroy()


def test_a_blocked_wait_and_a_watch_stop_when_the_slot_changes_hands(repo: Path):
    moved = pager._changed_hands(repo, "a")
    assert not moved()
    pager_onboard.leave(repo, "s-a")
    assert moved() and moved()
    assert not pager._changed_hands(repo, "gone")()  # nobody held it: a person's terminal keeps reading

    pager_onboard.join(repo, "a", "s-a")
    lines: list[str] = []
    real, sent = pager._beat, []

    def beat_then_hand_over(root, slot, suffix):
        real(root, slot, suffix)
        if not sent:
            sent.append(1)
            pager_onboard.join(repo, "a", "s-new", force=True)
            pager.page(repo, "a", "b", "for the new holder")

    pager._beat = beat_then_hand_over
    try:
        pager.watch(repo, "a", 3, emit=lines.append)
    finally:
        pager._beat = real
    assert lines == []
    assert not pager.watch(repo, "b", 0.1, emit=lines.append)


def test_clearing_another_chat_keeps_the_open_one(repo: Path, monkeypatch):
    import tkinter as tk

    from hive_planner.launcher import messages_window as mw

    chat.send(repo, "new:a", "one")
    chat.send(repo, "new:b", "two")
    monkeypatch.setattr(mw.messagebox, "askyesno", lambda *a, **k: True)
    app = tk.Tk()
    try:
        window = mw.MessagesWindow(app, lambda: repo)
        window.select(chat.dm_key("a"))
        window.on_clear(next(c for c in window.convs if c["key"] == chat.dm_key("b")))
        assert window.current == chat.dm_key("a") and chat.dm_key("b") not in [c["key"] for c in window.convs]
        window.on_clear(next(c for c in window.convs if c["key"] == chat.dm_key("a")))
        assert window.current != chat.dm_key("a")
    finally:
        app.destroy()


def test_the_persons_inbox_is_capped_per_sender(repo: Path):
    with (repo / pager.CONFIG_NAME).open("a", encoding="utf-8") as fh:
        fh.write("\n[timing]\ndepth_limit = 2\n")
    for n in range(3):
        pager._escalate(repo, f"alert {n}")
    pager.page(repo, "operator", "a", "one")
    pager.page(repo, "operator", "a", "two")
    with pytest.raises(pager.PagerError, match="depth limit"):
        pager.page(repo, "operator", "a", "three")
    assert pager.page(repo, "operator", "b", "still heard")["status"] == "pending"


def test_the_health_check_accepts_what_cleanup_moved_but_not_what_was_lost(repo: Path):
    import datetime as dt
    import shutil

    from hive_planner import pager_diag, pager_prune

    for body in ("one", "two", "three", "four"):
        sent = pager.page(repo, "b", "a", body)  # to b, from a
        if body != "two":
            pager.cancel(repo, sent["id"])
    now = dt.datetime.now(dt.timezone.utc)
    assert pager_prune._compact(repo, "b", now + dt.timedelta(days=1), now)

    def gaps():
        return [f for f in pager_diag.analyze(repo)["findings"] if f["check"] == "seq_gap"]

    assert gaps() == []
    shutil.rmtree(pager.store_paths(repo)["store"] / "history")  # history_days later
    assert gaps() == []
    mailbox = pager.slot_mailbox(repo, "b")
    lines = mailbox.read_bytes().splitlines(keepends=True)
    assert len(lines) >= 2
    mailbox.write_bytes(lines[-1])  # an open message really lost
    assert gaps()


def test_a_damaged_line_in_the_moved_list_loses_only_itself(repo: Path):
    from hive_planner import pager_prune

    (pager.ensure_store(repo)["slots"] / "b.moved").write_bytes(b"1\n\x00\xff\n7\n8\n")
    assert pager_prune.moved_seqs(repo, "b") == {1, 7, 8}
