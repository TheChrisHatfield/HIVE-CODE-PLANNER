"""R57: `interrupt_sensitivity: off` for an open speaker. The mic never lowers or cuts the model's voice."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from hive_planner.launcher.app import HivePlannerApp
from hive_planner.launcher.voice_panel_controller import VoicePanelController
from hive_planner.voice_bot import INTERRUPT_SENSITIVITIES, VoiceBotConfig
from hive_planner.voice_moshi import (
    BARGE_IN_PROFILES,
    KIND_AUDIO,
    BargeInGate,
    MoshiConversation,
)
from tests.test_voice_bot_r54 import (  # noqa: F401
    BLOCK,
    FRAME,
    SR,
    _mic,
    _play,
    _pull,
    _Reader,
    _Session,
    clock,
    speaker,
)

SHOUT = 0.9  # raw mic level far over every other setting


def test_every_config_value_has_a_profile() -> None:
    assert set(INTERRUPT_SENSITIVITIES) == set(BARGE_IN_PROFILES)


def test_gate_never_fires_and_never_counts() -> None:
    gate = BargeInGate(SR, "off")
    assert not any(gate.feed(1.0, BLOCK, held=False) for _ in range(250))
    assert gate.counting is False
    assert gate.feed(1.0, BLOCK, held=True) is False, "nothing renews a hold either"


def test_speaker_keeps_playing_at_full_volume_under_a_loud_mic(speaker) -> None:  # noqa: F811
    io, sd, clock = speaker
    io.set_interrupt_sensitivity("off")
    _play(io, 16)
    heard = []
    for _ in range(50):  # four seconds of a live call: one model frame in, one speaker block out
        _mic(sd, SHOUT, 4, clock)
        _play(io)
        heard.append(_pull(sd))
    assert np.allclose(np.concatenate(heard), 0.5), "every block at full volume, none dropped"
    snap = io.snapshot()
    assert snap["ducked"] is False
    assert snap["barge_in_hold"] is False


def test_conversation_drops_no_model_audio_under_a_loud_mic(clock) -> None:  # noqa: F811
    conv = MoshiConversation(_Session(), sensitivity="off")
    conv._reader = _Reader()
    passed = []
    for _ in range(25):
        passed.append(conv.handle_frame(KIND_AUDIO, b"x") is not None)
        for _ in range(4):
            clock.now += 0.02
            conv.feed_mic(np.full(BLOCK, SHOUT, dtype=np.float32))
    assert all(passed)


def test_config_and_settings_take_off(tmp_path: Path) -> None:
    assert VoiceBotConfig.from_dict({"interrupt_sensitivity": "off"}).interrupt_sensitivity == "off"
    (tmp_path / ".hive" / "voice-bot").mkdir(parents=True)
    app = HivePlannerApp.__new__(HivePlannerApp)
    app.config = SimpleNamespace(active_project=str(tmp_path))
    app.voice_controller = VoicePanelController(app._voice_project_root)
    shown: dict[str, str] = {}
    app.voice_card_label = SimpleNamespace(config=lambda **kw: shown.update(kw))
    value: list[str] = []
    app.voice_interrupt_var = SimpleNamespace(set=value.append)
    assert app._on_voice_interrupt_selected("Off").ok
    assert value[-1] == "Off"
    assert "interrupt_sensitivity: off" in shown["text"]
    saved = json.loads((tmp_path / ".hive" / "voice-bot" / "config.json").read_text(encoding="utf-8"))
    assert saved["interrupt_sensitivity"] == "off"


def test_the_dropdown_offers_every_value() -> None:
    source = inspect.getsource(HivePlannerApp._build_voice_settings)
    listed = '["' + '", "'.join(name.title() for name in INTERRUPT_SENSITIVITIES) + '"]'
    assert listed in source
