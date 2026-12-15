"""R143: the hands-off lock and the "Please wait" window of Auto organization."""

from __future__ import annotations

import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Self

import pytest
from test_pager_org import Desktop, _opener, own_keyboard_lock  # noqa: F401 - used by name

from hive_planner import input_lock, org_notice, pager, pager_org
from hive_planner.input_lock import KEYBOARD, MOUSE, InputLock

DOWN, UP, MOVE, BUTTON_DOWN, BUTTON_UP = 0x100, 0x101, 0x200, 0x201, 0x202


def test_real_input_is_held_back_but_hives_keys_pass() -> None:
    lock = InputLock()
    assert lock.swallows(KEYBOARD, DOWN, 0, ord("A")) and lock.swallows(MOUSE, MOVE, 0)
    assert lock.swallows(MOUSE, BUTTON_DOWN, 0)
    assert not lock.swallows(KEYBOARD, DOWN, 0x10, ord("V"))  # injected
    assert not lock.swallows(MOUSE, MOVE, 0x01)
    assert not lock.esc_pressed


def test_only_what_was_held_before_the_lock_is_released() -> None:
    lock = InputLock()
    lock.held_before = {0x11, 1}
    assert not lock.swallows(KEYBOARD, UP, 0, 0x11) and not lock.swallows(MOUSE, BUTTON_UP, 0)
    # tapped while locked: its release must not let go of a key Hive is holding
    assert lock.swallows(KEYBOARD, DOWN, 0, 0x11) and lock.swallows(KEYBOARD, UP, 0, 0x11)
    assert lock.swallows(MOUSE, BUTTON_DOWN, 0) and lock.swallows(MOUSE, BUTTON_UP, 0)


def test_esc_is_held_back_and_frees_everything() -> None:
    lock = InputLock()
    assert lock.swallows(KEYBOARD, DOWN, 0, 0x1B) and lock.esc_pressed
    assert not lock.swallows(MOUSE, MOVE, 0) and not lock.swallows(KEYBOARD, DOWN, 0, ord("A"))


def test_an_injected_esc_is_not_the_persons() -> None:
    lock = InputLock()
    assert not lock.swallows(KEYBOARD, DOWN, 0x10, 0x1B) and not lock.esc_pressed
    assert input_lock.MAX_LOCK_S <= 60


def test_esc_between_two_chats_is_not_forgotten(tmp_path: Path) -> None:
    desktop = Desktop(tmp_path)
    opener = _opener(desktop)
    opener.open_chat(tmp_path, "one")
    typed = len(desktop.typed)
    desktop.stop_asked = lambda: True
    with pytest.raises(pager.PagerError, match="Esc"):
        opener.open_chat(tmp_path, "two")
    assert len(desktop.typed) == typed


class Board:
    def __init__(self) -> None:
        self.shown: list[tuple[str, str, str]] = []

    def __call__(self) -> Self:
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def show(self, state: str, title: str, text: str) -> None:
        self.shown.append((state, title, text))


class Locking(Desktop):
    def __init__(self, root: Path, board: Board, **kwargs) -> None:
        super().__init__(root, **kwargs)
        self.log: list[str] = []

    @contextmanager
    def locked(self):
        self.log.append("lock")
        try:
            yield
        finally:
            self.log.append("free")


def _start(root: Path, desktop: Desktop, board: Board, sleeps: list | None = None) -> dict:
    def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(desktop.log[-1])

    return pager_org.start(root, pager_org.build_plan(3), _opener(desktop), report=lambda line: None, sleep=sleep,
                           timeout=2, notice=board)


def test_the_lock_covers_each_chats_typing_and_not_the_wait(tmp_path: Path) -> None:
    pager.ensure_store(tmp_path)
    board, sleeps = Board(), []
    desktop = Locking(tmp_path, board, deaf=("miner",))
    _start(tmp_path, desktop, board, sleeps)
    assert desktop.log == ["lock", "free"] * 3
    assert sleeps and set(sleeps) == {"free"}


def test_the_window_says_wait_then_almost_then_complete(tmp_path: Path) -> None:
    pager.ensure_store(tmp_path)
    board = Board()
    assert _start(tmp_path, Locking(tmp_path, board), board)["ok"]
    titles = [title for _, title, _ in board.shown]
    assert titles == ["Please wait"] * 4 + ["Please wait, almost complete"] * 2 + ["Complete"]
    assert board.shown[-1][0] == org_notice.DONE and org_notice.FREE in board.shown[-1][2]


def test_the_end_says_how_to_group_the_chats_where_the_editor_can(tmp_path: Path) -> None:
    for key, hinted in (("claude", True), ("zed", False)):
        root, board = tmp_path / key, Board()
        root.mkdir()
        pager.ensure_store(root)
        plan = pager_org.build_plan(2, name="core")
        assert pager_org.start(root, plan, _opener(Desktop(root), key), notice=board)["ok"]
        assert ("name it core." in board.shown[-1][2]) is hinted


def test_a_run_that_stops_says_so_and_frees_the_person(tmp_path: Path) -> None:
    pager.ensure_store(tmp_path)
    board = Board()
    assert not _start(tmp_path, Locking(tmp_path, board, deaf=("spec-writer",)), board)["ok"]
    state, title, text = board.shown[-1]
    assert (state, title) == (org_notice.STOPPED, "Stopped") and "did not join" in text and org_notice.FREE in text


def test_a_window_that_cannot_start_never_stops_the_run() -> None:
    with org_notice.Notice(["hive-no-such-program"]) as notice:
        notice.show(org_notice.DONE, "Complete", "x")


def test_a_window_that_is_late_is_ended_not_left_to_pop_up(monkeypatch) -> None:
    monkeypatch.setattr(org_notice, "_READY_S", 0.2)
    started: list[subprocess.Popen] = []
    real = subprocess.Popen
    monkeypatch.setattr(org_notice.subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    with org_notice.Notice([sys.executable, "-c", "import time; time.sleep(30)"]) as notice:
        assert notice._child is None
    assert started[0].wait(20) is not None


def test_a_new_run_closes_the_last_runs_window() -> None:
    command = [sys.executable, "-c", "import sys, time; print('ready', flush=True); time.sleep(30)"]
    with org_notice.Notice(command) as first:
        first.show(org_notice.DONE, "Complete", "x")
    with org_notice.Notice(command) as second:
        assert first._child.wait(20) is not None and second._child.poll() is None
    second._child.kill()


def test_a_long_error_is_cut_and_still_ends_with_the_all_clear() -> None:
    fitted = org_notice._fit("x" * 20000 + org_notice.FREE)
    assert len(fitted) <= org_notice._MAX_TEXT and fitted.endswith(org_notice.FREE)


def test_the_window_is_never_left_saying_wait(tmp_path: Path) -> None:
    heard = tmp_path / "heard"
    code = f"import sys, pathlib; print('ready', flush=True); pathlib.Path({str(heard)!r}).write_text(sys.stdin.read())"
    notice = org_notice.Notice([sys.executable, "-c", code])
    try:
        with notice:
            raise OSError("boom")
    except OSError:
        pass
    assert isinstance(notice._child, subprocess.Popen) and notice._child.wait(20) == 0
    assert '"state": "stopped"' in heard.read_text()


def test_the_packaged_app_is_asked_to_be_the_window_not_to_open_itself(monkeypatch) -> None:
    from hive_planner import frozen_entry

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert org_notice.Notice().command == [sys.executable, org_notice.FROZEN_FLAG]
    ran: list[int] = []
    monkeypatch.setattr(org_notice, "main", lambda: ran.append(1))
    monkeypatch.setattr(sys, "argv", ["HivePlanner.exe", org_notice.FROZEN_FLAG])
    assert frozen_entry.run() == 0 and ran == [1]
