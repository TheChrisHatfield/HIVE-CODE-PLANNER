"""R56: an interruption needs model speech to interrupt, and lasts only while the model still sends it."""

from __future__ import annotations

import numpy as np

from hive_planner.voice_moshi import KIND_AUDIO, MoshiConversation
from tests.test_voice_bot_r54 import (  # noqa: F401
    BLOCK,
    FRAME,
    LOUD,
    _mic,
    _play,
    _pull,
    _Session,
    clock,
    speaker,
)

SPEECH = b"L"
QUIET = b"S"


class _Reader:
    def append_bytes(self, payload):
        return np.full(FRAME, 0.2 if bytes(payload) == SPEECH else 0.0, dtype=np.float32)


def _conversation() -> MoshiConversation:
    conv = MoshiConversation(_Session())
    conv._reader = _Reader()
    return conv


def _say(conv: MoshiConversation, clock, seconds: float) -> None:  # noqa: F811
    for _ in range(int(round(seconds / 0.02))):
        clock.now += 0.02
        conv.feed_mic(np.full(BLOCK, LOUD, dtype=np.float32))


def _talk_over(conv: MoshiConversation, clock, seconds: float, model: bytes) -> list[bool]:  # noqa: F811
    """The user talks while one model frame arrives every 80 ms. True where that frame was let through."""
    passed = []
    for _ in range(int(round(seconds / 0.08))):
        passed.append(conv.handle_frame(KIND_AUDIO, model) is not None)
        _say(conv, clock, 0.08)
    return passed


# --- R56a: the conversation ---------------------------------------------------------------


def test_the_users_own_turn_does_not_drop_the_answer(clock) -> None:  # noqa: F811
    conv = _conversation()
    _say(conv, clock, 2.0)
    assert conv.handle_frame(KIND_AUDIO, SPEECH) is not None


def test_talking_over_the_model_still_drops_it(clock) -> None:  # noqa: F811
    conv = _conversation()
    assert conv.handle_frame(KIND_AUDIO, SPEECH) is not None
    _say(conv, clock, 0.3)
    assert conv.handle_frame(KIND_AUDIO, SPEECH) is None


def test_a_model_that_starts_during_the_users_turn_is_cut_at_the_next_mic_block(clock) -> None:  # noqa: F811
    conv = _conversation()
    _say(conv, clock, 1.0)
    assert conv.handle_frame(KIND_AUDIO, SPEECH) is not None, "one frame gets through"
    _say(conv, clock, 0.02)
    assert conv.handle_frame(KIND_AUDIO, SPEECH) is None


# --- R56b: the conversation ---------------------------------------------------------------


def test_hold_is_not_renewed_once_the_model_is_quiet(clock) -> None:  # noqa: F811
    conv = _conversation()
    conv.handle_frame(KIND_AUDIO, SPEECH)
    _say(conv, clock, 0.3)  # the barge-in opens
    _talk_over(conv, clock, 2.0, QUIET)  # the model has stopped; the user goes on
    clock.now += 0.1
    assert conv.handle_frame(KIND_AUDIO, SPEECH) is not None, "the answer is not dropped"


def test_hold_is_renewed_while_the_model_keeps_talking(clock) -> None:  # noqa: F811
    conv = _conversation()
    conv.handle_frame(KIND_AUDIO, SPEECH)
    _say(conv, clock, 0.3)
    assert _talk_over(conv, clock, 2.0, SPEECH) == [False] * 25
    assert conv.handle_frame(KIND_AUDIO, SPEECH) is None


def test_a_pause_in_the_users_speech_does_not_let_leftover_speech_through(clock) -> None:  # noqa: F811
    conv = _conversation()
    conv.handle_frame(KIND_AUDIO, SPEECH)
    _say(conv, clock, 0.3)
    assert _talk_over(conv, clock, 0.4, SPEECH) == [False] * 5
    for _ in range(5):  # 0.4 s with the user quiet and the model still talking
        assert conv.handle_frame(KIND_AUDIO, SPEECH) is None
        clock.now += 0.08
        for _ in range(4):
            conv.feed_mic(np.zeros(BLOCK, dtype=np.float32))


# --- R56a: the speaker --------------------------------------------------------------------


def test_speaker_turn_with_only_quiet_frames_queued_starts_no_hold(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    io.play(np.zeros(FRAME * 4, dtype=np.float32))
    _mic(sd, LOUD, 15, clock)
    snap = io.snapshot()
    assert snap["barge_in_hold"] is False
    assert snap["queued_samples"] == 0, "quiet frames are cleared so the answer is not delayed"
    _play(io)
    assert io.snapshot()["queued_samples"] == FRAME, "the answer is accepted"


def test_speaker_speech_that_just_played_can_still_be_interrupted(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    for _ in range(16):
        _pull(sd)
    _mic(sd, LOUD, 13, clock)  # opens 0.26 s after the last speech was played
    assert io.snapshot()["barge_in_hold"] is True


def test_speaker_speech_that_ended_a_while_ago_is_not_interrupted(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    for _ in range(16):
        _pull(sd)
    clock.now += 0.5
    _mic(sd, LOUD, 15, clock)
    assert io.snapshot()["barge_in_hold"] is False


def test_speaker_knows_whether_the_queued_speech_has_been_played(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    io.play(np.zeros(FRAME * 4, dtype=np.float32))
    for _ in range(15):
        _pull(sd)
    clock.now += 0.5
    _mic(sd, LOUD, 15, clock)
    assert io.snapshot()["barge_in_hold"] is True, "one speech frame is still queued"


def test_speaker_quiet_frames_behind_played_speech_start_no_hold(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    io.play(np.zeros(FRAME * 4, dtype=np.float32))
    for _ in range(16):
        _pull(sd)
    clock.now += 0.5
    _mic(sd, LOUD, 15, clock)
    assert io.snapshot()["barge_in_hold"] is False


# --- R56b: the speaker --------------------------------------------------------------------


def test_speaker_hold_is_not_renewed_without_leftover_speech(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    _mic(sd, LOUD, 15, clock)
    assert io.snapshot()["barge_in_hold"] is True
    _mic(sd, LOUD, 50, clock)  # the user talks for another second; nothing arrives from the model
    assert io.snapshot()["barge_in_hold"] is False
    _play(io)
    assert io.snapshot()["queued_samples"] == FRAME


def test_speaker_hold_is_renewed_while_leftover_speech_arrives(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    _mic(sd, LOUD, 15, clock)
    for _ in range(12):
        _play(io)  # dropped by the hold
        _mic(sd, LOUD, 4, clock)
    snap = io.snapshot()
    assert snap["barge_in_hold"] is True
    assert snap["queued_samples"] == 0


# --- both together ------------------------------------------------------------------------


def _call(speaker_parts, *, model_until: float, user: tuple[float, float], answer_at: float) -> tuple[int, int, float]:
    """One call on a 20 ms grid. Returns answer frames lost, answer frames kept, leftover seconds heard."""
    io, sd, clock = speaker_parts
    conv = _conversation()
    lost = kept = 0
    leftover = 0.0
    cut_at = user[0] + 0.35  # the sustain time and one speaker block
    for i in range(int(round((answer_at + 1.0) / 0.02))):
        t = (i + 1) * 0.02
        _mic(sd, LOUD if user[0] <= t < user[1] else 0.0, 1, clock)
        chunk = io.read(0.0)
        if chunk is not None:
            conv.feed_mic(chunk)
        if i % 4 == 0:
            in_answer = t >= answer_at
            pcm = conv.handle_frame(KIND_AUDIO, SPEECH if in_answer or t < model_until else QUIET)
            before = io.snapshot()["queued_samples"]
            if pcm is not None:
                io.play(pcm)
            if in_answer:
                if io.snapshot()["queued_samples"] > before:
                    kept += 1
                else:
                    lost += 1
        if i % 4 == 2:
            out = _pull(sd)
            if cut_at <= t < answer_at and float(np.abs(out).max()) > 0.05:
                leftover += 0.08
    return lost, kept, leftover


def test_an_answer_right_after_the_users_turn_is_heard_from_its_first_frame(speaker) -> None:  # noqa: F811
    lost, kept, _ = _call(speaker, model_until=1.0, user=(4.0, 6.0), answer_at=6.2)
    assert lost == 0
    assert kept >= 12, "about one second of answer was offered"


def test_an_answer_right_after_a_real_interruption_is_heard_and_the_leftover_is_not(speaker) -> None:  # noqa: F811
    lost, kept, leftover = _call(speaker, model_until=4.6, user=(4.0, 7.0), answer_at=7.3)
    assert lost == 0
    assert kept >= 12, "about one second of answer was offered"
    assert leftover == 0.0


def test_a_model_that_talks_through_the_whole_interruption_stays_silenced(speaker) -> None:  # noqa: F811
    _, _, leftover = _call(speaker, model_until=7.0, user=(4.0, 7.0), answer_at=9.0)
    assert leftover == 0.0
