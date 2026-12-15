"""PersonaPlex_migrate PP24: the user's words come from speech-to-text and start RAG references.

No model and no GPU: the worker loop runs on a thread with a fake engine, and the working-copy
turn code runs with a fake speech-to-text client and a fake RAG manager. A live call is PP-T17.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import queue
import subprocess
import sys
import textwrap
import threading
import types
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("numpy", reason="optional test dependency: numpy")

import numpy as np

from hive_planner.voice_bot import VoiceBotConfig
from hive_planner.voice_moshi_server import moshi_child_env, personaplex_stt_tree
from hive_planner.voice_moshi_stt_worker import (
    WorkerHandle,
    pin_worker_to_card,
    run_worker_loop,
    use_moshi_tree,
    wait_worker_ready,
)

ROOT = Path(__file__).resolve().parents[1]
WORKING_COPY = ROOT / "code-improvements" / "personaplex-migrate" / "moshi"
LAUNCHER = ROOT / "scripts" / "personaplex_server.py"
VAD_TURNS = WORKING_COPY / "moshi" / "inference_utils" / "vad_turn_manager.py"
MOSHI_RAG_TURNS = Path(r"D:\DRIVE_DOWNLOADS\moshi-rag-src\moshi\moshi\inference_utils\turn_manager.py")
# sha256 of Moshi-RAG `inference_utils/turn_manager.py` with LF line ends (R43, R44, R45 state).
VAD_TURNS_SHA256 = "ce9e00d7a91ab93c657397d04b307d899babd164449b8a5e43dde604fe776a5b"


def _lf_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


# ---------------------------------------------------------------------------
# Worker: plain words, tree choice, fast failure
# ---------------------------------------------------------------------------


class _WordSTT:
    """Fake engine: one word object per audio frame, like upstream `STTWordMessage`."""

    def __init__(self, vad_callback=None):
        self._vad = vad_callback
        self._out: asyncio.Queue | None = None
        self.frames = 0

    async def start_up(self):
        self._out = asyncio.Queue()

    async def send_audio(self, audio):
        self.frames += 1
        self._vad(0.25)
        self._out.put_nowait(types.SimpleNamespace(text=f" w{self.frames}", start_time=0.0))

    async def shutdown(self):
        self._out.put_nowait(None)

    async def __aiter__(self):
        while True:
            msg = await self._out.get()
            if msg is None:
                break
            yield msg


def _run_fake_worker(plain_words: bool) -> list[tuple[str, object]]:
    in_q: queue.Queue = queue.Queue()
    out_q: queue.Queue = queue.Queue()
    thread = threading.Thread(
        target=lambda: asyncio.run(run_worker_loop(in_q, out_q, _WordSTT, plain_words=plain_words)),
        daemon=True,
    )
    thread.start()
    in_q.put(("start", None))
    in_q.put(("audio", np.zeros(8, dtype=np.float32)))
    in_q.put(("audio", np.zeros(8, dtype=np.float32)))
    in_q.put(("stop", None))
    in_q.put(("quit", None))
    thread.join(10.0)
    assert not thread.is_alive()
    got = []
    while not out_q.empty():
        got.append(out_q.get_nowait())
    return got


def test_plain_words_cross_as_strings():
    got = _run_fake_worker(plain_words=True)
    words = [payload for kind, payload in got if kind == "word"]
    assert words == [" w1", " w2"]
    assert all(type(word) is str for word in words)
    assert [payload for kind, payload in got if kind == "vad"] == [0.25, 0.25]


def test_default_still_sends_the_engine_message_object():
    got = _run_fake_worker(plain_words=False)
    words = [payload for kind, payload in got if kind == "word"]
    assert [word.text for word in words] == [" w1", " w2"]


def _fake_moshi_rag_tree(base: Path) -> Path:
    tree = base / "rag-tree"
    (tree / "moshi" / "stt").mkdir(parents=True)
    (tree / "moshi" / "stt" / "local_stt.py").write_text("", encoding="utf-8")
    return tree


def test_use_moshi_tree_puts_the_tree_first(tmp_path: Path):
    tree = str(_fake_moshi_rag_tree(tmp_path))
    path = ["working-copy", tree, "other"]
    use_moshi_tree(tree, modules={}, path=path)
    assert path == [tree, "working-copy", "other"]


def test_use_moshi_tree_refuses_a_second_tree_in_one_process(tmp_path: Path):
    tree = str(_fake_moshi_rag_tree(tmp_path))
    path = ["working-copy"]
    with pytest.raises(RuntimeError, match="already imported"):
        use_moshi_tree(tree, modules={"moshi.models": object()}, path=path)
    assert path == ["working-copy"]


def test_use_moshi_tree_refuses_a_tree_without_speech_to_text(tmp_path: Path):
    with pytest.raises(RuntimeError, match="local_stt.py"):
        use_moshi_tree(str(tmp_path), modules={}, path=[])


class _Cuda:
    def __init__(self, started: bool):
        self._started = started

    def is_initialized(self):
        return self._started


def test_pin_makes_the_stt_card_the_only_card():
    env: dict[str, str] = {}
    assert pin_worker_to_card("cuda:1", env, modules={}) == "cuda:0"
    assert env == {"CUDA_VISIBLE_DEVICES": "1", "CUDA_DEVICE_ORDER": "PCI_BUS_ID"}


def test_pin_counts_inside_an_inherited_list_and_falls_back_to_the_card_index():
    env = {"CUDA_VISIBLE_DEVICES": "3,5", "CUDA_DEVICE_ORDER": "FASTEST_FIRST"}
    assert pin_worker_to_card("cuda:1", env, modules={}) == "cuda:0"
    assert env == {"CUDA_VISIBLE_DEVICES": "5", "CUDA_DEVICE_ORDER": "FASTEST_FIRST"}
    # The speech child is pinned to card 0 (Settings gpu_index); the STT card 1 is outside that list.
    env = {"CUDA_VISIBLE_DEVICES": "0"}
    assert pin_worker_to_card("cuda:1", env, modules={}) == "cuda:0"
    assert env["CUDA_VISIBLE_DEVICES"] == "1"


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_pin_leaves_cpu_and_unnumbered_devices_alone(device: str):
    env: dict[str, str] = {}
    assert pin_worker_to_card(device, env, modules={}) == device
    assert env == {}


def test_pin_does_nothing_once_cuda_has_started():
    env: dict[str, str] = {}
    torch_mod = types.SimpleNamespace(cuda=_Cuda(started=True))
    assert pin_worker_to_card("cuda:1", env, modules={"torch": torch_mod}) == "cuda:1"
    assert env == {}
    assert pin_worker_to_card("cuda:1", env, modules={"torch": types.SimpleNamespace(cuda=_Cuda(False))}) == "cuda:0"


class _Proc:
    def __init__(self, alive: bool, exitcode=None):
        self._alive = alive
        self.exitcode = exitcode
        self.terminated = False

    def is_alive(self):
        return self._alive

    def terminate(self):
        self.terminated = True


def test_wait_ready_raises_at_once_when_the_worker_died():
    handle = WorkerHandle(queue.Queue(), queue.Queue())
    proc = _Proc(alive=False, exitcode=1)
    with pytest.raises(RuntimeError, match="exited while loading"):
        wait_worker_ready(handle, proc, ready_timeout=600.0, poll_s=0.01)
    assert not proc.terminated


def test_wait_ready_returns_when_ready_and_times_out_otherwise():
    out_q: queue.Queue = queue.Queue()
    handle = WorkerHandle(queue.Queue(), out_q)
    out_q.put(("ready", None))
    wait_worker_ready(handle, _Proc(alive=True), ready_timeout=5.0, poll_s=0.05)

    stuck = WorkerHandle(queue.Queue(), queue.Queue())
    proc = _Proc(alive=True)
    with pytest.raises(RuntimeError, match="not ready"):
        wait_worker_ready(stuck, proc, ready_timeout=0.05, poll_s=0.01)
    assert proc.terminated


# ---------------------------------------------------------------------------
# Hive: child environment
# ---------------------------------------------------------------------------


def _cfg(tmp_path: Path, rag_tree: Path, **extra) -> VoiceBotConfig:
    src = tmp_path / "personaplex-migrate" / "moshi"
    src.mkdir(parents=True, exist_ok=True)
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    env = {
        "PYTHONPATH": os.pathsep.join([str(stubs), str(rag_tree)]),
        "HIVE_STT_WORKER": "1",
        "HIVE_STT_INT8": "1",
        "HIVE_STT_DEVICE": "cuda:1",
        "HIVE_STT_NO_GRAPH": "1",
    }
    env.update(extra.pop("env", {}))
    config = extra.pop("moshi_model_config", None)
    if config is not None:  # the four Moshi-RAG keys are set together or not at all
        extra.update(
            moshi_q8_weights=str(tmp_path / "rag.q8.safetensors"),
            moshi_mimi_weights=str(tmp_path / "rag.mimi.safetensors"),
            moshi_tokenizer=str(tmp_path / "rag.tok.model"),
            moshi_model_config=config,
        )
    return VoiceBotConfig(
        speech_child="personaplex",
        personaplex_src=str(src),
        personaplex_weights=str(tmp_path / "w.safetensors"),
        personaplex_mimi=str(tmp_path / "m.safetensors"),
        personaplex_tokenizer=str(tmp_path / "t.model"),
        moshi_rag_env=env,
        **extra,
    )


def test_child_env_keeps_stt_flags_and_names_the_worker_tree(tmp_path: Path):
    tree = _fake_moshi_rag_tree(tmp_path)
    config = tmp_path / "config.local.json"
    config.write_text("{}", encoding="utf-8")
    cfg = _cfg(tmp_path, tree, moshi_model_config=str(config))
    env = moshi_child_env({}, cfg)
    assert env["HIVE_STT_WORKER"] == "1"
    assert env["HIVE_STT_MOSHI_PATH"] == str(tree)
    assert env["HIVE_STT_CONFIG"] == str(config)
    assert (env["HIVE_STT_INT8"], env["HIVE_STT_DEVICE"]) == ("1", "cuda:1")
    # The worker pins itself to that card, so graphs work: the no-graph flag is not passed on.
    assert "HIVE_STT_NO_GRAPH" not in env
    # PP7: the speech child itself never gets the Moshi-RAG tree, whatever the folder is called.
    entries = env["PYTHONPATH"].split(os.pathsep)
    assert str(tree) not in entries
    assert entries[-1] == cfg.personaplex_src
    assert str(tmp_path / "stubs") in entries


def test_child_env_drops_a_missing_config_file(tmp_path: Path):
    tree = _fake_moshi_rag_tree(tmp_path)
    cfg = _cfg(tmp_path, tree, moshi_model_config=str(tmp_path / "absent.json"))
    env = moshi_child_env({"HIVE_STT_CONFIG": "stale"}, cfg)
    assert env["HIVE_STT_WORKER"] == "1"
    assert "HIVE_STT_CONFIG" not in env


@pytest.mark.parametrize("device", ["cpu", ""])
def test_child_env_keeps_the_no_graph_flag_when_no_card_is_pinned(tmp_path: Path, device: str):
    tree = _fake_moshi_rag_tree(tmp_path)
    cfg = _cfg(tmp_path, tree, env={"HIVE_STT_DEVICE": device})
    env = moshi_child_env({}, cfg)
    assert env["HIVE_STT_WORKER"] == "1"
    assert env["HIVE_STT_NO_GRAPH"] == "1"


@pytest.mark.parametrize("case", ["flag_off", "retrieval_off", "no_tree"])
def test_child_env_has_no_worker_without_flag_retrieval_or_tree(tmp_path: Path, case: str):
    tree = _fake_moshi_rag_tree(tmp_path)
    if case == "flag_off":
        cfg = _cfg(tmp_path, tree, env={"HIVE_STT_WORKER": "0"})
    elif case == "retrieval_off":
        cfg = _cfg(tmp_path, tree, retrieval_enabled=False)
    else:
        empty = tmp_path / "moshi-rag-src"
        empty.mkdir()
        cfg = _cfg(tmp_path, empty)
    env = moshi_child_env({"HIVE_STT_MOSHI_PATH": "stale", "HIVE_STT_CONFIG": "stale"}, cfg)
    assert env["HIVE_STT_WORKER"] == "0"
    for name in ("HIVE_STT_INT8", "HIVE_STT_DEVICE", "HIVE_STT_NO_GRAPH", "HIVE_STT_MOSHI_PATH", "HIVE_STT_CONFIG"):
        assert name not in env


def test_stt_tree_is_the_entry_that_holds_local_stt(tmp_path: Path):
    tree = _fake_moshi_rag_tree(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    assert personaplex_stt_tree(os.pathsep.join([str(other), "", str(tree)])) == str(tree)
    assert personaplex_stt_tree(str(other)) is None
    assert personaplex_stt_tree("") is None


# ---------------------------------------------------------------------------
# Working copy: turn manager copy, turns, server wiring
# ---------------------------------------------------------------------------


def test_vad_turn_manager_is_the_moshi_rag_file():
    assert _lf_sha256(VAD_TURNS) == VAD_TURNS_SHA256
    if MOSHI_RAG_TURNS.is_file():
        assert _lf_sha256(MOSHI_RAG_TURNS) == VAD_TURNS_SHA256


@contextmanager
def _working_moshi():
    import importlib

    root = str(WORKING_COPY)
    saved = {key: sys.modules[key] for key in list(sys.modules) if key == "moshi" or key.startswith("moshi.")}
    for key in saved:
        del sys.modules[key]
    saved_path = list(sys.path)
    sys.path[:] = [root] + [p for p in saved_path if p != root]
    importlib.invalidate_caches()
    try:
        yield
    finally:
        for key in list(sys.modules):
            if key == "moshi" or key.startswith("moshi."):
                del sys.modules[key]
        sys.modules.update(saved)
        sys.path[:] = saved_path


class _FakeClient:
    """What `SttWorkerClient` gives a call: start_up, send_audio, shutdown, async iteration."""

    def __init__(self, mimi=None, vad_callback=None):
        self.vad_callback = vad_callback
        self.audio: list[np.ndarray] = []
        self.started = 0
        self.stopped = 0
        self.fail_audio = False
        self._out: asyncio.Queue = asyncio.Queue()

    async def start_up(self):
        self.started += 1

    async def send_audio(self, audio):
        if self.fail_audio:
            raise OSError("pipe closed")
        assert audio.ndim == 1 and audio.dtype == np.float32
        self.audio.append(audio)

    async def shutdown(self):
        self.stopped += 1
        self._out.put_nowait(None)

    def word(self, text):
        self._out.put_nowait(text)

    async def __aiter__(self):
        while True:
            msg = await self._out.get()
            if msg is None:
                break
            yield msg


class _FakeRag:
    def __init__(self, fail: bool = False):
        self.contexts: list[str] = []
        self.fail = fail
        self.cancelled = 0

    async def trigger(self, task_group, wait_steps=0, handle_reference_fn=None, context_provider=None):
        if self.fail:
            raise RuntimeError("llm down")
        assert wait_steps == 0
        self.contexts.append(context_provider())

    async def _cancel_and_await_pending(self):
        self.cancelled += 1


def _speech(turns, steps: int = 6) -> None:
    for _ in range(steps):
        turns.stt.vad_callback(0.1)  # low value: the user is speaking


def _silence(turns, steps: int = 4) -> None:
    for _ in range(steps):
        turns.stt.vad_callback(0.9)  # high value: the user is silent


def _play(script, rag=None):
    """Run `script(turns, tg)` inside a live TaskGroup with the word loop running."""
    pytest.importorskip("torch")
    rag = rag if rag is not None else _FakeRag()
    box: dict = {}

    async def run():
        from moshi.inference_utils import stt_turns

        turns = stt_turns.SttTurns(_FakeClient, rag, None)
        box["turns"] = turns
        await turns.start()
        async with asyncio.TaskGroup() as tg:
            turns.task_group = tg
            tg.create_task(turns.recv_loop())
            try:
                await script(turns)
                await asyncio.sleep(0.05)
            finally:
                await turns.close()

    with _working_moshi():
        asyncio.run(asyncio.wait_for(run(), 10.0))
    return box["turns"], rag


async def _warm(turns) -> None:
    """Past the 20-step VAD warm-up, model speaking, user silent."""
    for _ in range(24):
        turns.stt.vad_callback(0.9)
        turns.on_model_token(3, None)


def test_user_words_become_user_lines_and_a_pause_starts_one_reference():
    async def script(turns):
        await _warm(turns)
        turns.on_model_token(260, " Hello")
        _speech(turns)
        turns.on_model_token(3, None)  # VAD turn state moves on a model step
        assert turns.turn_manager.active_speaker == "user"
        turns.stt.word(" what")
        turns.stt.word(" is")
        turns.stt.word(" hive")
        await asyncio.sleep(0.05)
        _silence(turns)
        turns.on_model_token(3, None)  # first pause of the turn: R44
        await asyncio.sleep(0.05)
        turns.on_model_token(261, " Hive")  # the model answers: text is held, then hand-back
        turns.on_model_token(3, None)
        await asyncio.sleep(0.05)

    turns, rag = _play(script)
    assert len(rag.contexts) == 1, "one reference for the turn: the pause started it, Rule B is skipped"
    assert rag.contexts[0].split("\n")[-1] == "user:  what is hive"
    assert turns.turn_manager.active_speaker == "model"
    lines = turns.turn_manager.get_context().split("\n")
    assert lines[0].startswith("moshi:") and "Hello" in lines[0]
    assert lines[1] == "user:  what is hive"
    assert lines[2].startswith("moshi:") and "Hive" in lines[2]


def test_words_after_the_pause_start_one_more_reference_with_the_whole_turn():
    async def script(turns):
        await _warm(turns)
        _speech(turns)
        turns.on_model_token(3, None)
        turns.stt.word(" Hello.")
        await asyncio.sleep(0.05)
        _silence(turns)
        turns.on_model_token(3, None)  # pause after "Hello.": R44 starts a reference
        await asyncio.sleep(0.05)
        _speech(turns)
        turns.on_model_token(3, None)
        turns.stt.word(" What")
        turns.stt.word(" port?")
        await asyncio.sleep(0.05)
        _silence(turns)
        turns.on_model_token(3, None)  # second pause in the same turn: no event (once per turn)
        await asyncio.sleep(0.05)
        turns.on_model_token(261, " The")
        turns.on_model_token(3, None)  # hand-back
        await asyncio.sleep(0.05)

    _, rag = _play(script)
    user_lines = [[line for line in ctx.split("\n") if line.startswith("user:")][-1] for ctx in rag.contexts]
    assert user_lines == ["user:  Hello.", "user:  Hello. What port?"]


def test_a_second_user_turn_starts_a_second_reference():
    async def script(turns):
        await _warm(turns)
        for word in (" first", " second"):
            _speech(turns)
            turns.on_model_token(3, None)
            turns.stt.word(word)
            await asyncio.sleep(0.05)
            _silence(turns)
            turns.on_model_token(3, None)
            await asyncio.sleep(0.05)  # the reference start is a task: let it read the context
            turns.on_model_token(261, " ok")
            turns.on_model_token(3, None)
            await asyncio.sleep(0.05)

    _, rag = _play(script)
    assert len(rag.contexts) == 2
    assert rag.contexts[0].endswith("user:  first")
    assert rag.contexts[1].endswith("user:  second")


def test_model_tokens_alone_never_start_a_reference():
    async def script(turns):
        await _warm(turns)
        for piece in (" user", ":", " hello", " moshi", ":"):
            turns.on_model_token(300, piece)

    turns, rag = _play(script)
    assert rag.contexts == []
    assert "\nuser:" not in turns.turn_manager.get_context()


def test_a_failed_reference_start_does_not_end_the_call():
    async def script(turns):
        await _warm(turns)
        _speech(turns)
        turns.on_model_token(3, None)
        turns.stt.word(" hi")
        await asyncio.sleep(0.05)
        _silence(turns)
        turns.on_model_token(3, None)
        await asyncio.sleep(0.05)
        turns.on_model_token(261, " still")  # the frame loop keeps running

    turns, rag = _play(script, rag=_FakeRag(fail=True))
    assert rag.contexts == []
    assert "still" in turns.turn_manager.get_context() or turns.turn_manager.model_text_buffer


def test_audio_is_queued_as_float32_and_a_feed_error_is_swallowed():
    async def script(turns):
        await turns.send_audio(np.zeros((2, 960), dtype=np.float64))
        await turns.send_audio(np.zeros(0, dtype=np.float32))
        turns.stt.fail_audio = True
        await turns.send_audio(np.zeros(1920, dtype=np.float32))
        turns.stt.fail_audio = False
        await turns.send_audio(np.zeros(1920, dtype=np.float32))  # feed stays off after a failure

    turns, _ = _play(script)
    assert [a.shape for a in turns.stt.audio] == [(1920,)]
    assert turns.stt.audio[0].dtype == np.float32


def _gate_run(script, gate_rms=None, environ=None):
    """Build one SttTurns on the working copy and run `script(turns, stt_turns)`; returns the fake client."""
    pytest.importorskip("torch")
    box: dict = {}

    async def run():
        from moshi.inference_utils import stt_turns

        if environ is not None:
            box["env_level"] = stt_turns.gate_rms_from_env(environ)
        turns = stt_turns.SttTurns(_FakeClient, _FakeRag(), None, gate_rms=gate_rms)
        box["client"] = turns.stt
        await script(turns, stt_turns)

    with _working_moshi():
        asyncio.run(asyncio.wait_for(run(), 10.0))
    return box


_QUIET = np.zeros(1920, dtype=np.float32)
_LOUD = np.full(1920, 0.05, dtype=np.float32)


async def _feed(turns, frame, count):
    for _ in range(count):
        await turns.send_audio(frame)


def test_gate_feeds_the_call_start_then_pauses_on_a_quiet_mic_once_the_vad_reads_silent():
    async def script(turns, mod):
        await _feed(turns, _QUIET, 40)  # 3.2 s warm-up: fed although quiet
        assert len(turns.stt.audio) == 40
        _silence(turns)  # VAD history reads silent
        await _feed(turns, _QUIET, 30)
        assert len(turns.stt.audio) == 40, "quiet mic after the warm-up: nothing is fed"

    _gate_run(script)


def test_gate_opens_on_sound_and_sends_the_two_frames_before_it_first():
    async def script(turns, mod):
        await _feed(turns, _QUIET, 40)
        _silence(turns)
        marks = [np.full(1920, 0.001 * (i + 1), dtype=np.float32) for i in range(5)]
        for frame in marks:  # quiet, each one different so the order can be read back
            await turns.send_audio(frame)
        fed = len(turns.stt.audio)
        await turns.send_audio(_LOUD)
        new = turns.stt.audio[fed:]
        assert len(new) == 3
        assert float(new[0][0]) == pytest.approx(0.004) and float(new[1][0]) == pytest.approx(0.005)
        assert float(new[2][0]) == pytest.approx(0.05)

    _gate_run(script)


def test_gate_stays_open_through_a_short_pause_and_while_the_vad_still_reads_speech():
    async def script(turns, mod):
        await _feed(turns, _QUIET, 40)
        _silence(turns)
        await _feed(turns, _QUIET, 10)
        await turns.send_audio(_LOUD)
        fed = len(turns.stt.audio)
        await _feed(turns, _QUIET, 5)  # 0.4 s: shorter than the 0.48 s minimum
        assert len(turns.stt.audio) == fed + 5
        _speech(turns)  # the VAD still reads speech: quiet audio keeps flowing
        await _feed(turns, _QUIET, 30)
        assert len(turns.stt.audio) == fed + 35
        await _feed(turns, _QUIET, 10)  # 3 s of quiet in all: closes whatever the VAD reads
        assert len(turns.stt.audio) == fed + 37

    _gate_run(script)


def test_gate_off_feeds_every_sample_and_the_level_comes_from_the_environment():
    async def script(turns, mod):
        _silence(turns)
        await _feed(turns, _QUIET, 80)
        assert len(turns.stt.audio) == 80

    box = _gate_run(script, gate_rms=0.0, environ={"HIVE_STT_GATE_RMS": "0"})
    assert box["env_level"] == 0.0
    assert _gate_run(script, gate_rms=0.0, environ={"HIVE_STT_GATE_RMS": "0.02"})["env_level"] == 0.02
    for bad in ("", "abc", "-1"):
        assert _gate_run(script, gate_rms=0.0, environ={"HIVE_STT_GATE_RMS": bad})["env_level"] == 0.008


def test_close_ends_the_word_loop_and_drops_the_pending_reference():
    async def script(turns):
        await _warm(turns)

    turns, rag = _play(script)  # returning at all proves the word loop ended
    assert turns.stt.started == 1
    assert turns.stt.stopped == 1
    assert rag.cancelled == 1

    async def twice():
        await turns.close()

    asyncio.run(twice())
    assert turns.stt.stopped == 1, "close is safe to call twice"


def test_server_feeds_the_worker_and_keeps_the_text_token_path_as_fallback():
    src = (WORKING_COPY / "moshi" / "server.py").read_text(encoding="utf-8")
    assert "await turns.send_audio(pcm)" in src
    assert "turns.on_model_token(text_token, _text)" in src
    assert "turns.on_model_token(text_token, None)" in src
    assert "tg.create_task(turns.recv_loop())" in src
    assert "tg.create_task(opus_loop_then_close_stt())" in src
    assert "stt_turns.LocalSpeechToText" in src
    # Speech-to-text off: the PP8 path is unchanged.
    assert "self.turn_manager.feed_token(text_token, _text)" in src
    # The model's words still go to the client as 0x02 on both paths (PP9).
    assert src.count('msg = b"\\x02" + bytes(_text, encoding="utf8")') == 1


# ---------------------------------------------------------------------------
# Launcher: worker start and install (real launcher in a subprocess, worker start stubbed)
# ---------------------------------------------------------------------------

def test_launcher_prints_turn_and_reference_lines_but_not_per_token_lines():
    import importlib.util
    import io
    import logging

    spec = importlib.util.spec_from_file_location("personaplex_server_for_log_test", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stream = io.StringIO()
    names = module.RAG_LOGGERS
    saved = [(logging.getLogger(n), logging.getLogger(n).level, list(logging.getLogger(n).handlers)) for n in names]
    try:
        module.show_rag_log_lines(stream)
        module.show_rag_log_lines(stream)  # second call adds nothing
        turns = logging.getLogger("moshi.inference_utils.vad_turn_manager")
        turns.info("[VAD] User started speaking (history=['0.1'])")
        turns.info("[Display Model] 'Hello'")
        turns.info("[Buffered User] 'hi'")
        turns.info("[VAD] User stopped speaking but LM buffer empty, remaining in user turn")
        logging.getLogger("moshi.inference_utils.rag_manager").info("[Reference] Started new reference generation task in background")
        logging.getLogger("moshi.reference.llm_reference_generator").warning("[Reference] slow")
    finally:
        for logger, level, handlers in saved:
            logger.handlers[:] = handlers
            logger.setLevel(level)
    lines = stream.getvalue().splitlines()
    assert len(lines) == 3
    assert "[VAD] User started speaking" in lines[0]
    assert "[Reference] Started new reference generation task" in lines[1]
    assert "WARNING" in lines[2]


DRIVER = textwrap.dedent(
    """
    import json, sys

    sys.path.insert(0, {src!r})
    sys.path.insert(0, {scripts!r})
    sys.path.insert(0, {wc!r})
    import hive_planner.voice_moshi_stt_worker as worker
    import personaplex_server as ps
    import moshi.server as srv

    seen = {{}}

    def fake_start(spec):
        seen["spec"] = dict(spec)
        if {fail!r}:
            raise RuntimeError("no gpu")
        return worker.WorkerHandle(__import__("queue").Queue(), __import__("queue").Queue())

    worker.start_stt_worker = fake_start
    srv.main = lambda: None
    ps.main({argv!r})

    from moshi.inference_utils import stt_turns

    factory = stt_turns.LocalSpeechToText
    client = factory(mimi=None, vad_callback=lambda v: None) if factory is not None else None
    print("RESULT=" + json.dumps({{
        "spec": seen.get("spec"),
        "installed": factory is not None,
        "client": type(client).__name__ if client is not None else None,
        "moshi_file": sys.modules["moshi"].__file__,
    }}))
    """
)


def _launcher_ready() -> bool:
    if not (WORKING_COPY / "moshi" / "__init__.py").is_file() or not LAUNCHER.is_file():
        return False
    probe = subprocess.run(
        [sys.executable, "-c", "import torch, sphn, safetensors, sentencepiece, aiohttp"],
        capture_output=True,
        text=True,
        check=False,
    )
    return probe.returncode == 0


def _run_launcher(tmp_path: Path, extra_env: dict[str, str], *, fail: bool = False) -> tuple[dict, str]:
    paths = {}
    for name in ("lm.safetensors", "mimi.safetensors", "tok.model"):
        file = tmp_path / name
        file.write_bytes(b"x")
        paths[name] = str(file)
    argv = [
        "--host", "127.0.0.1", "--port", "8998", "--device", "cuda",
        "--moshi-weight", paths["lm.safetensors"],
        "--mimi-weight", paths["mimi.safetensors"],
        "--tokenizer", paths["tok.model"],
        "--static", "none",
    ]
    driver = tmp_path / "driver.py"
    driver.write_text(
        DRIVER.format(src=str(ROOT / "src"), scripts=str(LAUNCHER.parent), wc=str(WORKING_COPY), argv=argv, fail=fail),
        encoding="utf-8",
    )
    env = dict(os.environ)
    for name in ("HIVE_STT_WORKER", "HIVE_STT_MOSHI_PATH", "HIVE_STT_CONFIG", "HIVE_RETRIEVAL_SOURCES"):
        env.pop(name, None)
    env.update(
        {
            "LLM_BASE_URL": "http://127.0.0.1:9/v1",
            "LLM_API_KEY": "test",
            "LLM_MODEL_NAME": "test",
            "REFERENCE_ENCODER_URL": "http://127.0.0.1:9",
        }
    )
    env.update(extra_env)
    proc = subprocess.run([sys.executable, str(driver)], capture_output=True, text=True, env=env, timeout=180, check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
    line = next(ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT="))
    return json.loads(line[len("RESULT="):]), proc.stdout


@pytest.mark.skipif(not _launcher_ready(), reason="working copy or torch/sphn runtime unavailable")
def test_launcher_starts_the_worker_on_the_moshi_rag_tree_and_installs_it(tmp_path: Path):
    tree = _fake_moshi_rag_tree(tmp_path)
    result, out = _run_launcher(
        tmp_path,
        {"HIVE_STT_WORKER": "1", "HIVE_STT_MOSHI_PATH": str(tree), "HIVE_STT_CONFIG": str(tmp_path / "c.json")},
    )
    spec = result["spec"]
    assert spec["moshi_path"] == str(tree)
    assert spec["plain_words"] is True
    assert spec["pin_device"] is True
    assert spec["config"] == str(tmp_path / "c.json")
    assert spec["mimi"] == str(tmp_path / "mimi.safetensors")
    assert spec["scripts_dir"] == str(LAUNCHER.parent)
    assert result["installed"] and result["client"] == "SttWorkerClient"
    assert "q8 stt worker ready" in out
    # The speech process itself stays on the working copy (PP7).
    assert Path(result["moshi_file"]).resolve().is_relative_to(WORKING_COPY.resolve())


@pytest.mark.skipif(not _launcher_ready(), reason="working copy or torch/sphn runtime unavailable")
def test_launcher_without_the_flag_starts_no_worker(tmp_path: Path):
    result, out = _run_launcher(tmp_path, {})
    assert result["spec"] is None
    assert not result["installed"]
    assert "q8 stt worker" not in out


@pytest.mark.skipif(not _launcher_ready(), reason="working copy or torch/sphn runtime unavailable")
def test_launcher_serves_speech_when_the_worker_fails(tmp_path: Path):
    tree = _fake_moshi_rag_tree(tmp_path)
    result, out = _run_launcher(tmp_path, {"HIVE_STT_WORKER": "1", "HIVE_STT_MOSHI_PATH": str(tree)}, fail=True)
    assert result["spec"]["config"] is None
    assert not result["installed"]
    assert "q8 stt worker failed" in out

    missing, out2 = _run_launcher(tmp_path, {"HIVE_STT_WORKER": "1"})
    assert missing["spec"] is None and not missing["installed"]
    assert "HIVE_STT_MOSHI_PATH is not set" in out2
