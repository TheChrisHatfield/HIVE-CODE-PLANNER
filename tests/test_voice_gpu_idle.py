"""Voice_Bot R58: the voice models load on demand, unload when idle, and never load over other work."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest

from hive_planner import voice_gpu_budget as budget
from hive_planner import voice_moshi as vm
from hive_planner import voice_moshi_server as vms
from hive_planner.config import RepoPaths
from hive_planner.launcher import voice_panel_controller as vpc
from hive_planner.voice_bot import VoiceBotConfig, save_voice_bot_config

from hive_planner.voice_gpu_budget import free_mib as real_free_mib  # conftest replaces the module name


PERSONAPLEX = {  # the config refuses speech_child=personaplex without these four
    "speech_child": "personaplex", "personaplex_src": "s", "personaplex_weights": "w",
    "personaplex_mimi": "m", "personaplex_tokenizer": "t",
}


class Child:
    def __init__(self, name: str, log: list[str], running: bool = True) -> None:
        self.name, self.log, self.running = name, log, running

    def stop(self) -> None:
        self.log.append(self.name)
        self.running = False


class Timer:
    made: list["Timer"] = []

    def __init__(self, seconds, function) -> None:
        self.seconds, self.function = seconds, function
        self.started = self.cancelled = False
        Timer.made.append(self)

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True


@pytest.fixture
def children(monkeypatch):
    stopped: list[str] = []
    for attr in ("SERVER", "LLM", "ENCODER"):
        monkeypatch.setattr(vpc, attr, Child(attr, stopped))
    monkeypatch.setattr(vpc, "drop_held_session", lambda: None)
    return stopped


@pytest.fixture
def ctrl(tmp_path: Path, monkeypatch):
    save_voice_bot_config(RepoPaths(root=tmp_path), VoiceBotConfig(voice_layer="moshi", moshi_autostart=True))
    Timer.made = []
    made = vpc.VoicePanelController(lambda: tmp_path, timer_factory=Timer)
    monkeypatch.setattr(made, "_servers_still_answering", lambda: [])
    return made


class Running(threading.Thread):
    def is_alive(self) -> bool:
        return True


def test_defaults_are_load_on_mic_and_twenty_seconds(tmp_path: Path):
    assert budget.load_prefs(tmp_path) == budget.RuntimePrefs(keep_voice_ready=False, idle_unload_s=20)
    assert budget.load_prefs(None) == budget.RuntimePrefs()


@pytest.mark.parametrize("text", ["", "[]", "{", '{"idle_unload_s": -1}', '{"idle_unload_s": "5"}', '{"idle_unload_min": 10}',
                                  '{"keep_voice_ready": "false"}'])
def test_a_bad_prefs_file_gives_the_defaults(tmp_path: Path, text: str):
    path = budget.prefs_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    assert budget.load_prefs(tmp_path) == budget.RuntimePrefs()


def test_saved_prefs_come_back_and_config_json_is_not_touched(ctrl, tmp_path: Path):
    config = tmp_path / ".hive" / "voice-bot" / "config.json"
    before = config.read_bytes()
    assert ctrl.set_gpu_prefs(idle_unload_s=1800) == (True, "Saved.")
    assert ctrl.gpu_prefs() == budget.RuntimePrefs(keep_voice_ready=False, idle_unload_s=1800)
    assert config.read_bytes() == before


def test_a_project_without_a_voice_config_still_keeps_its_own_choice(tmp_path: Path):
    made = vpc.VoicePanelController(lambda: tmp_path, timer_factory=Timer)
    assert made.set_gpu_prefs(idle_unload_s=3600) == (True, "Saved.")
    assert budget.load_prefs(tmp_path).idle_unload_s == 3600
    assert made.gpu_prefs().idle_unload_s == 3600


def test_free_mib_reads_nvidia_smi_and_is_empty_when_it_cannot():
    def ok(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 0, stdout="0, 15611\n1, 11807\n", stderr="")

    def fails(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 9, stdout="0, 5\n", stderr="")

    def missing(cmd, **_kw):
        raise FileNotFoundError(cmd[0])

    assert real_free_mib(run=ok) == {0: 15611, 1: 11807}
    assert real_free_mib(run=fails) == {}
    assert real_free_mib(run=missing) == {}


def test_shortfall_names_the_full_card_and_its_parts():
    wanted = [("speech", 0, 10800), ("the reference encoder", 1, 3600), ("the reference writer", 1, 1800)]
    assert budget.shortfall(wanted, {0: 15000, 1: 15000}) is None
    assert budget.shortfall(wanted, {}) is None
    text = budget.shortfall(wanted, {0: 15000, 1: 4000})
    assert text is not None and text.startswith("GPU 1 has 3.9 GB free")
    assert "the reference encoder, the reference writer" in text


def _cold(monkeypatch, free: dict[int, int], *, server_running: bool = False, encoder_up: bool = False):
    monkeypatch.setattr(budget, "free_mib", lambda: free)
    monkeypatch.setattr(vms, "SERVER", Child("s", [], running=server_running))
    monkeypatch.setattr(vms, "ENCODER", Child("e", [], running=False))
    monkeypatch.setattr(vms, "LLM", Child("l", [], running=False))
    monkeypatch.setattr(vms, "reference_encoder_reachable", lambda _env: encoder_up)
    monkeypatch.setattr(vms, "rag_llm_reachable", lambda _env: False)
    return budget.shortfall_before_load(VoiceBotConfig(**PERSONAPLEX))


def test_the_check_counts_only_what_still_has_to_load(monkeypatch):
    monkeypatch.delenv("HIVE_ENCODER_INT8", raising=False)
    monkeypatch.delenv("HIVE_STT_DEVICE", raising=False)
    tight = {0: 15000, 1: 4000}
    assert "GPU 1" in _cold(monkeypatch, tight)
    assert _cold(monkeypatch, tight, encoder_up=True) is None
    assert "GPU 0" in _cold(monkeypatch, {0: 8000, 1: 15000})
    assert _cold(monkeypatch, {0: 100, 1: 100}, server_running=True) is None


def test_the_mic_gate_refuses_a_cold_load_on_a_full_card_and_starts_nothing(tmp_path: Path, monkeypatch):
    cfg = VoiceBotConfig(voice_layer="moshi", moshi_autostart=True, **PERSONAPLEX)
    monkeypatch.setattr(vm, "_probe_code", lambda _url: "moshi_unreachable")
    monkeypatch.setattr(vm, "moshi_http_up", lambda _url: False)
    monkeypatch.setattr(vm, "hive_owned_env_stale", lambda *a, **k: False)
    monkeypatch.setattr(vm, "_personaplex_preflight", lambda _cfg: pytest.fail("preflight starts helpers"))
    monkeypatch.setattr(budget, "shortfall_before_load", lambda _cfg: "GPU 1 is full")
    assert vm.moshi_listen_gate(cfg) == "gpu_memory_busy"
    assert budget.LAST_SHORTFALL == "GPU 1 is full"
    assert "ype the instruction" in vm.MOSHI_SPOKEN["gpu_memory_busy"]


@pytest.mark.parametrize("keep", [False, True])
def test_opening_the_app_loads_only_when_keep_ready_is_on(ctrl, tmp_path: Path, keep: bool):
    budget.save_prefs(tmp_path, budget.RuntimePrefs(keep_voice_ready=keep))
    calls: list[object] = []
    thread = ctrl.prestart_moshi(gate=lambda cfg: calls.append(cfg) or "moshi_server_timeout")
    if thread is not None:
        thread.join(5)
    assert len(calls) == int(keep)


def test_the_idle_timer_is_armed_and_stops_only_what_hive_started(ctrl, children):
    ctrl._arm_idle_unload()
    (timer,) = Timer.made
    assert timer.seconds == 20 and timer.started and not timer.cancelled
    assert ctrl.gpu_state() is not None
    timer.function()
    assert children == ["SERVER", "LLM", "ENCODER"]
    assert ctrl.gpu_state() is None
    assert any("unloaded after the mic was off" in n for n in ctrl.call_notices)


def test_a_call_that_is_running_is_never_unloaded(ctrl, children):
    ctrl._arm_idle_unload()
    ctrl._talk_thread = Running()
    Timer.made[0].function()
    assert children == []
    ok, message = ctrl.release_gpus()
    assert not ok and "call is running" in message
    assert children == []


@pytest.mark.parametrize("prefs", [budget.RuntimePrefs(idle_unload_s=0), budget.RuntimePrefs(keep_voice_ready=True)])
def test_never_and_keep_ready_arm_no_timer(ctrl, children, tmp_path: Path, prefs):
    budget.save_prefs(tmp_path, prefs)
    ctrl._arm_idle_unload()
    assert Timer.made == []


def test_nothing_loaded_means_no_timer(ctrl, monkeypatch):
    for attr in ("SERVER", "LLM", "ENCODER"):
        monkeypatch.setattr(vpc, attr, Child(attr, [], running=False))
    ctrl._arm_idle_unload()
    assert Timer.made == [] and ctrl.gpu_state() is None


def test_release_cancels_the_timer_and_names_servers_it_left_alone(ctrl, children, monkeypatch):
    ctrl._arm_idle_unload()
    monkeypatch.setattr(ctrl, "_servers_still_answering", lambda: ["reference writer"])
    ok, message = ctrl.release_gpus()
    assert ok and "reference writer" in message and "left alone" in message
    assert Timer.made[0].cancelled
    assert children == ["SERVER", "LLM", "ENCODER"]


def test_a_mic_press_cancels_the_timer_and_the_end_of_the_call_arms_a_new_one(
    tmp_path: Path, monkeypatch, children
):
    save_voice_bot_config(RepoPaths(root=tmp_path), VoiceBotConfig(voice_layer="moshi", moshi_autostart=True))
    Timer.made = []
    cancelled_at_gate: list[bool] = []

    def gate(_cfg, abort=None):
        cancelled_at_gate.append(Timer.made[0].cancelled)  # before the load, not only after the call
        return "moshi_server_timeout"

    made = vpc.VoicePanelController(lambda: tmp_path, timer_factory=Timer, listen_gate=gate)
    made._arm_idle_unload()
    made.on_mic(True)
    made._talk_thread.join(5)
    assert cancelled_at_gate == [True]
    assert len(Timer.made) == 2 and Timer.made[1].started and not Timer.made[1].cancelled


def test_a_memory_refusal_shows_which_card(tmp_path: Path, monkeypatch):
    save_voice_bot_config(RepoPaths(root=tmp_path), VoiceBotConfig(voice_layer="moshi", moshi_autostart=True))
    monkeypatch.setattr(budget, "LAST_SHORTFALL", "GPU 1 is full")
    made = vpc.VoicePanelController(lambda: tmp_path, listen_gate=lambda _cfg, abort=None: "gpu_memory_busy")
    made.on_mic(True)
    made._talk_thread.join(5)
    assert any("GPU 1 is full" in n for n in made.call_notices)


@pytest.fixture
def tk_root():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no Tk: {exc}")
    yield root
    root.destroy()


def test_the_panel_line_shows_while_models_are_loaded_and_a_click_releases(tk_root):
    from hive_planner.launcher.voice_panel import VoicePanel

    state = {"text": "Voice models are on the GPU"}
    clicked: list[bool] = []
    panel = VoicePanel(tk_root, gpu_state=lambda: state["text"], on_release=lambda: clicked.append(True))
    panel.pack()
    panel._sync_gpu_line()
    tk_root.update()
    assert panel._gpu_line.cget("text") == "Voice models are on the GPU"
    panel._gpu_line.event_generate("<Button-1>")
    tk_root.update()
    assert clicked == [True]
    state["text"] = None
    for _ in range(30):
        panel._sync_gpu_line()
    assert panel._gpu_line.cget("text") == ""


def test_settings_show_and_save_the_two_choices(tmp_path: Path, monkeypatch, tk_root):
    from hive_planner.launcher import app as appmod
    from hive_planner.portable_runtime import clear_stale_tk_library_env

    cfg_dir, project = tmp_path / "cfg", tmp_path / "project"
    cfg_dir.mkdir()
    project.mkdir()
    (cfg_dir / "config.json").write_text('{"onboarding_complete": true}', encoding="utf-8")
    monkeypatch.setattr("hive_planner.launcher.config.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.runtime_paths.default_config_dir", lambda: cfg_dir)
    monkeypatch.setattr("hive_planner.launcher.agent_control.start_agent_control", lambda _app: None)
    monkeypatch.setattr(appmod.HivePlannerApp, "_active_linked_root", lambda _self: project)
    monkeypatch.setattr(appmod.HivePlannerApp, "_voice_project_root", lambda _self: project)  # never the checkout
    clear_stale_tk_library_env()
    app = appmod.HivePlannerApp(tk_root)
    tk_root.update()

    assert app.voice_load_var.get() == appmod.VOICE_LOAD_CHOICES[0]
    assert app.voice_idle_var.get() == "After 20 seconds"
    app.voice_idle_var.set("After 30 minutes")
    app._on_voice_gpu_prefs_selected()
    assert budget.load_prefs(project) == budget.RuntimePrefs(keep_voice_ready=False, idle_unload_s=1800)
    budget.save_prefs(project, budget.RuntimePrefs(idle_unload_s=0))
    app._refresh_voice_gpu_prefs_widgets()
    assert app.voice_idle_var.get() == "Never"


def test_mic_off_starts_the_clock_and_a_slow_worker_does_not_hold_the_cards(ctrl, children, monkeypatch):
    monkeypatch.setattr(vpc, "close_live_session", lambda: None)
    worker = Running()
    worker.join = lambda timeout=None: None  # type: ignore[method-assign]  # still alive after the join
    ctrl._talk_thread, ctrl._talk_stop = worker, threading.Event()
    ctrl.on_mic(False)
    (timer,) = Timer.made
    assert timer.started and timer.seconds == budget.DEFAULT_IDLE_UNLOAD_S < 30
    timer.function()
    assert children == ["SERVER", "LLM", "ENCODER"]


def test_mic_off_reaches_the_encoder_wait(monkeypatch, tmp_path: Path):
    seen: list[object] = []
    weights = tmp_path / "w"
    weights.write_text("x", encoding="utf-8")
    cfg = VoiceBotConfig(voice_layer="moshi", encoder_config=str(weights), encoder_weights=str(weights))

    class Encoder:
        running, _log_path = False, None

        def ensure(self, *_args, abort=None, **_kw):
            seen.append(abort)
            return "moshi_unreachable"

    monkeypatch.setattr(vms, "ENCODER", Encoder())
    monkeypatch.setattr(vms, "reference_encoder_reachable", lambda _env: False)
    monkeypatch.setattr(vms, "encoder_cuda_device_for_spawn", lambda _cfg, _env: 1)
    stop = threading.Event()
    env = {"REFERENCE_ENCODER_URL": "http://127.0.0.1:8011"}
    vms.ensure_loopback_encoder(cfg, env, abort=stop.is_set)
    assert seen == [stop.is_set]


def test_a_second_mic_off_does_not_push_the_unload_back(ctrl, children, monkeypatch):
    monkeypatch.setattr(vpc, "close_live_session", lambda: None)
    worker = Running()
    worker.join = lambda timeout=None: None  # type: ignore[method-assign]
    ctrl._talk_thread, ctrl._talk_stop = worker, threading.Event()
    ctrl.on_mic(False)
    ctrl.on_mic(False)
    assert len(Timer.made) == 1 and not Timer.made[0].cancelled


def test_two_arms_at_once_leave_one_timer_that_cancel_reaches(ctrl, children, monkeypatch):
    def slow_prefs():
        time.sleep(0.05)
        return budget.RuntimePrefs()

    monkeypatch.setattr(ctrl, "gpu_prefs", slow_prefs)
    threads = [threading.Thread(target=ctrl._arm_idle_unload) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert sum(t.started and not t.cancelled for t in Timer.made) == 1
    ctrl._cancel_idle_unload()
    assert all(t.cancelled for t in Timer.made)


def test_the_timer_thread_does_not_drop_a_call_that_is_about_to_start(ctrl, children):
    new_call = threading.Thread(target=lambda: None)  # assigned, not started
    ctrl._talk_thread, ctrl._talk_stop = new_call, threading.Event()
    ctrl._idle_unload()
    assert ctrl._talk_thread is new_call


def test_a_failed_start_unloads_without_replacing_its_error(tmp_path: Path, children):
    save_voice_bot_config(RepoPaths(root=tmp_path), VoiceBotConfig(voice_layer="moshi", moshi_autostart=True))
    Timer.made = []
    made = vpc.VoicePanelController(
        lambda: tmp_path, timer_factory=Timer, listen_gate=lambda _cfg, abort=None: "moshi_server_timeout"
    )
    made.on_mic(True)
    made._talk_thread.join(5)
    notices = list(made.call_notices)
    Timer.made[-1].function()
    assert children == ["SERVER", "LLM", "ENCODER"] and made.call_notices == notices
