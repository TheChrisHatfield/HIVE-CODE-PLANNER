"""R54: a short mic noise does not cut the model off; the speaker rebuilds a reserve after it runs dry."""

from __future__ import annotations

import numpy as np
import pytest

from hive_planner import voice_moshi as vm
from hive_planner.voice_moshi import (
    KIND_AUDIO,
    PLAY_PREROLL_SAMPLES,
    PLAY_REBUILD_FRAMES,
    BargeInGate,
    MoshiConversation,
    SoundDeviceIO,
)

SR = 24_000
FRAME = 1920
BLOCK = 480  # 20 ms mic block
LOUD = 0.04


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def perf_counter(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Stream:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.samplerate = kwargs.get("samplerate")

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def close(self) -> None: ...


class _Sd:
    def __init__(self) -> None:
        self.mic: _Stream
        self.out: _Stream

    def InputStream(self, **kwargs):  # noqa: N802
        self.mic = _Stream(**kwargs)
        return self.mic

    def OutputStream(self, **kwargs):  # noqa: N802
        self.out = _Stream(**kwargs)
        return self.out


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(vm, "time", fake)
    return fake


@pytest.fixture
def speaker(clock):
    sd = _Sd()
    io = SoundDeviceIO(sample_rate=SR, sounddevice=sd)
    io.open()
    yield io, sd, clock
    io.close()


def _mic(sd: _Sd, level: float, blocks: int, clock: _Clock) -> None:
    for _ in range(blocks):
        clock.now += 0.02
        sd.mic.kwargs["callback"](np.full((BLOCK, 1), level, dtype=np.float32), BLOCK, None, None)


def _play(io: SoundDeviceIO, frames: int = 1) -> None:
    io.play(np.full(FRAME * frames, 0.5, dtype=np.float32))


def _pull(sd: _Sd, samples: int = FRAME) -> np.ndarray:
    out = np.zeros((samples, 1), dtype=np.float32)
    sd.out.kwargs["callback"](out, samples, None, None)
    return out[:, 0]


def test_gate_needs_a_quarter_second_of_loud_audio() -> None:
    gate = BargeInGate(SR)
    fired = [gate.feed(0.5, BLOCK, held=False) for _ in range(13)]
    assert fired == [False] * 12 + [True]


def test_gate_bridges_a_syllable_gap_but_not_a_pause() -> None:
    gate = BargeInGate(SR)
    for _ in range(8):
        gate.feed(0.5, BLOCK, held=False)
    for _ in range(5):  # 0.1 s quiet
        gate.feed(0.0, BLOCK, held=False)
    assert [gate.feed(0.5, BLOCK, held=False) for _ in range(5)] == [False] * 4 + [True]
    for _ in range(6):  # 0.12 s quiet
        gate.feed(0.0, BLOCK, held=False)
    assert not gate.counting
    assert gate.feed(0.5, BLOCK, held=False) is False


def test_gate_keeps_an_open_barge_in_open_with_one_block() -> None:
    assert BargeInGate(SR).feed(0.5, BLOCK, held=True) is True


def test_short_blips_keep_the_queued_speech(speaker) -> None:
    io, sd, clock = speaker
    _play(io, 16)
    queued = io.snapshot()["queued_samples"]
    for _ in range(10):
        _mic(sd, LOUD, 4, clock)  # 80 ms click or breath
        _mic(sd, 0.0, 20, clock)
    snap = io.snapshot()
    assert snap["queued_samples"] == queued
    assert snap["barge_in_hold"] is False


def test_sustained_speech_still_cuts_the_model_off(speaker) -> None:
    io, sd, clock = speaker
    _play(io, 16)
    _mic(sd, LOUD, 15, clock)
    snap = io.snapshot()
    assert snap["queued_samples"] == 0
    assert snap["barge_in_hold"] is True


class _Session:
    closed = False

    def send_audio(self, packet) -> None: ...


class _Reader:
    def append_bytes(self, payload):  # noqa: ARG002
        return np.full(FRAME, 0.2, dtype=np.float32)


class _Segmenter:
    def __init__(self) -> None:
        self.pushed = 0

    def push(self, chunk):
        self.pushed += int(np.asarray(chunk).size)
        return []

    def reset(self) -> None:
        self.pushed = 0


def _conversation() -> tuple[MoshiConversation, _Segmenter]:
    conv = MoshiConversation(_Session())
    conv._reader = _Reader()
    segmenter = _Segmenter()
    conv._segmenter = segmenter
    return conv, segmenter


def test_blip_does_not_drop_model_frames(clock) -> None:
    conv, _ = _conversation()
    for _ in range(4):
        conv.feed_mic(np.full(BLOCK, LOUD, dtype=np.float32))
    assert conv.handle_frame(KIND_AUDIO, b"x") is not None


def test_speech_to_task_keeps_the_start_of_an_interruption(clock) -> None:
    conv, segmenter = _conversation()
    conv.handle_frame(KIND_AUDIO, b"x")  # model audible: echo-mute on
    for _ in range(13):
        conv.feed_mic(np.full(BLOCK, LOUD, dtype=np.float32))
    assert segmenter.pushed == 13 * BLOCK


def test_blip_during_echo_mute_is_not_given_to_speech_to_task(clock) -> None:
    conv, segmenter = _conversation()
    conv.handle_frame(KIND_AUDIO, b"x")
    for _ in range(4):
        conv.feed_mic(np.full(BLOCK, LOUD, dtype=np.float32))
    for _ in range(10):
        conv.feed_mic(np.zeros(BLOCK, dtype=np.float32))
    clock.now += vm.ECHO_MUTE_S + 0.01
    conv.feed_mic(np.zeros(BLOCK, dtype=np.float32))
    assert segmenter.pushed == BLOCK


def _run_dry(io: SoundDeviceIO, sd: _Sd) -> None:
    io.play(np.full(PLAY_PREROLL_SAMPLES, 0.5, dtype=np.float32))
    _pull(sd, PLAY_PREROLL_SAMPLES + FRAME)
    assert io.snapshot()["underruns"] == 1


def test_after_running_dry_the_speaker_waits_for_a_reserve(speaker) -> None:
    io, sd, clock = speaker
    _run_dry(io, sd)
    for _ in range(PLAY_REBUILD_FRAMES - 1):
        clock.now += 0.08
        _play(io)
        assert np.allclose(_pull(sd), 0.0)
        assert io.snapshot()["rebuilding"] is True
    clock.now += 0.08
    _play(io)
    assert np.allclose(_pull(sd), 0.5)
    assert io.snapshot()["rebuilding"] is False
    assert io.snapshot()["underruns"] == 1


def test_a_last_short_chunk_is_not_held(speaker) -> None:
    io, sd, clock = speaker
    _run_dry(io, sd)
    _play(io)
    clock.now += vm.PLAY_IDLE_UNPRIME_S
    _pull(sd)
    assert io.snapshot()["rebuilding"] is False


@pytest.mark.parametrize("end", ["mute", "barge_in", "close"])
def test_mute_barge_in_and_close_end_the_wait(speaker, end) -> None:
    io, sd, _clock = speaker
    _run_dry(io, sd)
    if end == "mute":
        io.set_muted(True)
    elif end == "barge_in":
        _play(io)
        io._drop_playback_for_barge_in()
    else:
        io.close()
    assert io.snapshot()["rebuilding"] is False


def test_a_dry_queue_under_jitter_stops_repeating(speaker) -> None:
    """One lost second of reserve, then frames 0 to 30 ms late: one rebuild pause, not a hole each time."""
    io, sd, clock = speaker
    _run_dry(io, sd)
    rng = np.random.default_rng(0)
    start = clock.now
    events = [(0.08 * i + rng.uniform(0, 0.03), 0) for i in range(600)]
    events += [(0.08 * i + 0.095, 1) for i in range(600)]
    for at, kind in sorted(events):
        clock.now = start + at
        if kind == 0:
            _play(io)
        else:
            _pull(sd)
    assert io.snapshot()["underruns"] <= 2


def test_an_expired_wait_does_not_skip_the_phrase_gap_buffer(speaker) -> None:
    """A late tail that runs dry after a long silence: the next phrase still waits as before."""
    io, sd, clock = speaker
    _run_dry(io, sd)
    _play(io, PLAY_REBUILD_FRAMES)
    _pull(sd)
    clock.now += vm.PLAY_IDLE_UNPRIME_S
    _pull(sd, FRAME * PLAY_REBUILD_FRAMES)  # drains the tail and runs dry again
    assert io.snapshot()["primed"] is False
    _play(io)  # one frame of the next phrase, then nothing for half a second
    clock.now += vm.PLAY_IDLE_UNPRIME_S
    assert np.allclose(_pull(sd), 0.0), "one frame is under the phrase-gap buffer"
