"""R55: the model's volume dips at the first loud sound, speech is dropped only if it lasts, sensitivity is a setting."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from hive_planner import voice_moshi as vm
from hive_planner.launcher.app import HivePlannerApp
from hive_planner.launcher.voice_panel_controller import VoicePanelController
from hive_planner.voice_bot import VoiceBotConfig, VoiceBotError
from hive_planner.voice_moshi import BARGE_IN_PROFILES, DUCK_GAIN, BargeInGate, SoundDeviceIO, block_level
from tests.test_voice_bot_r54 import BLOCK, FRAME, LOUD, SR, _mic, _play, _pull, _Sd, clock, speaker  # noqa: F401


def test_first_loud_block_lowers_the_voice_and_keeps_it(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    assert np.allclose(_pull(sd), 0.5)
    _mic(sd, LOUD, 1, clock)
    out = _pull(sd)
    assert out[0] == pytest.approx(0.5), "the change ramps"
    assert np.allclose(out[int(SR * vm.DUCK_RAMP_S) :], 0.5 * DUCK_GAIN)
    assert io.snapshot()["ducked"] is True
    assert io.snapshot()["queued_samples"] == 14 * FRAME, "nothing is thrown away"


def test_volume_returns_after_a_blip_and_no_speech_is_lost(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    _mic(sd, LOUD, 4, clock)
    _pull(sd)
    _mic(sd, 0.0, 6, clock)
    _pull(sd)  # ramps back up
    assert np.allclose(_pull(sd), 0.5)
    assert io.snapshot()["ducked"] is False
    assert io.snapshot()["queued_samples"] == 13 * FRAME


def test_speech_that_lasts_drops_the_queue(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    _play(io, 16)
    _mic(sd, LOUD, 13, clock)
    assert io.snapshot()["queued_samples"] == 0
    assert np.allclose(_pull(sd), 0.0)


@pytest.mark.parametrize(("name", "blocks"), [("low", 18), ("normal", 13), ("high", 10)])
def test_each_setting_has_its_own_sustain_time(name: str, blocks: int) -> None:
    gate = BargeInGate(SR, name)
    fired = [gate.feed(0.9, BLOCK, held=False) for _ in range(blocks)]
    assert fired == [False] * (blocks - 1) + [True]


@pytest.mark.parametrize(("rms", "hears"), [(0.023, {"high"}), (0.035, {"high", "normal"}), (0.06, {"high", "normal", "low"})])
def test_each_setting_has_its_own_level(rms: float, hears: set[str]) -> None:
    level = block_level(np, np.full(BLOCK, rms, dtype=np.float32))
    assert {name for name, (need, _) in BARGE_IN_PROFILES.items() if level >= need} == hears


def test_config_default_and_refusal() -> None:
    assert VoiceBotConfig().interrupt_sensitivity == "normal"
    assert VoiceBotConfig.from_dict({"interrupt_sensitivity": "high"}).interrupt_sensitivity == "high"
    with pytest.raises(VoiceBotError, match="interrupt_sensitivity"):
        VoiceBotConfig.from_dict({"interrupt_sensitivity": "max"})


def test_setting_is_saved_and_shown(tmp_path: Path) -> None:
    (tmp_path / ".hive" / "voice-bot").mkdir(parents=True)
    ctrl = VoicePanelController(lambda: tmp_path)
    assert ctrl.status()["interrupt_sensitivity"] == "normal"
    result = ctrl.set_interrupt_sensitivity("High")
    assert result.ok, result.message
    saved = json.loads((tmp_path / ".hive" / "voice-bot" / "config.json").read_text(encoding="utf-8"))
    assert saved["interrupt_sensitivity"] == "high"
    assert ctrl.status()["interrupt_sensitivity"] == "high"
    assert ctrl.set_interrupt_sensitivity("loudest").ok is False
    assert ctrl.status()["interrupt_sensitivity"] == "high"


def test_settings_dropdown_saves_and_refreshes(tmp_path: Path) -> None:
    (tmp_path / ".hive" / "voice-bot").mkdir(parents=True)
    app = HivePlannerApp.__new__(HivePlannerApp)
    app.config = SimpleNamespace(active_project=str(tmp_path))
    app.voice_controller = VoicePanelController(app._voice_project_root)
    shown: dict[str, str] = {}
    app.voice_card_label = SimpleNamespace(config=lambda **kw: shown.update(kw))
    value: list[str] = []
    app.voice_interrupt_var = SimpleNamespace(set=value.append)
    assert app._on_voice_interrupt_selected("Low").ok
    assert value[-1] == "Low"
    assert "interrupt_sensitivity: low" in shown["text"]


def test_io_setting_reaches_the_conversation(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_run(url, **kwargs):
        seen.update(kwargs)
        return {"error": ""}

    monkeypatch.setattr(vm, "run_conversation", fake_run)
    monkeypatch.setattr(vm, "open_session", lambda url, timeout=0: SimpleNamespace(close=lambda: None, closed=False))
    io = SoundDeviceIO(sounddevice=_Sd(), sensitivity="low")
    vm.talk("ws://127.0.0.1:9/api/chat", io, stop=threading.Event())
    assert seen["sensitivity"] == "low"


def test_the_setting_applies_to_the_speaker_path(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    io.set_interrupt_sensitivity("low")
    _play(io, 16)
    _mic(sd, 0.035, 30, clock)  # loud for "normal", not for "low"
    assert io.snapshot()["queued_samples"] == 16 * FRAME
    assert io.snapshot()["ducked"] is False
