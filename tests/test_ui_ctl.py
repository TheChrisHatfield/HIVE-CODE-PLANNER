"""The named controls (`ctl.*`) and the routes that need no window (`diag.pulse`, `diag.threads`, `diag.emergency`)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hive_planner.launcher import agent_control, ui_ctl, ui_diag


@pytest.fixture()
def app(tmp_path):
    saved = ui_ctl.mode()
    ui_ctl._mode["value"] = "full"
    ui_ctl._log.clear()
    # root None: the window thread is this one, so a control runs where it is called
    yield SimpleNamespace(root=None, config=SimpleNamespace(active_project=str(tmp_path), api_token="s3cret-value"))
    ui_ctl._mode["value"] = saved


def run(app, action, **args):
    return agent_control.dispatch_app_action(app, action, args)


def test_every_action_is_listed_and_off_ui():
    for name in ("diag.pulse", "diag.threads", "diag.emergency", "ctl.list", "ctl.run", "ctl.log", "ctl.mode"):
        assert name in agent_control.ACTIONS and name in agent_control.OFF_UI_ACTIONS


def test_list_has_risks_and_a_hung_window_control(app):
    rows = {r["name"]: r for r in run(app, "ctl.list")["controls"]}
    assert rows["controls.unstick"]["risk"] == "guarded" and rows["window.raise"]["risk"] == "safe"
    assert rows["loop.agnostic.stop"]["needs_ui"] is False
    assert all(r["about"] for r in rows.values())


def test_guarded_needs_confirm_and_the_mode_limits(app):
    assert run(app, "ctl.run", name="bg.cancel")["error"] == "confirm_required"
    app.root = None
    app._bg_generation, app._python_scan_active = 4, True
    done = run(app, "ctl.run", name="bg.cancel", confirm=True)
    assert done["ok"] and app._bg_generation == 5 and done["risk"] == "guarded"
    assert run(app, "ctl.mode", mode="safe")["ok"]  # lowering never asks
    assert run(app, "ctl.run", name="bg.cancel", confirm=True)["error"] == "mode_forbids_guarded"
    assert run(app, "ctl.mode", mode="read_only")["ok"]
    assert run(app, "ctl.run", name="window.update")["error"] == "mode_read_only"
    assert run(app, "ctl.mode", mode="full")["error"] == "confirm_required"  # raising asks
    assert run(app, "ctl.mode", mode="full", confirm=True)["mode"] == "full"
    assert run(app, "ctl.mode", mode="loud")["ok"] is False
    assert run(app, "ctl.run", name="nope")["error"] == "no_such_control"


def test_log_records_refusals_and_hides_secrets(app):
    run(app, "ctl.run", name="bg.cancel")
    run(app, "ctl.run", name="config.set", key="touch_keep_focus", value=True, confirm=True, api_token="abc")
    log = run(app, "ctl.log")["log"]
    assert [row["name"] for row in log][:2] == ["bg.cancel", "config.set"]
    assert log[0]["ok"] is False and log[0]["error"] == "confirm_required"
    assert log[1]["args"]["api_token"] == "[redacted]"


def test_a_control_that_raises_is_reported_not_thrown(app):
    out = run(app, "ctl.run", name="controls.refresh")  # the Controls tab is not built here
    assert out["ok"] is False and "not built" in out["error"]


def test_config_set_checks_key_and_value(app):
    assert "key must be" in run(app, "ctl.run", name="config.set", key="python_executable", value="x", confirm=True)["error"]
    assert "whole number" in run(app, "ctl.run", name="config.set", key="voice_panel_width", value="wide", confirm=True)["error"]


def test_loop_stop_and_resume_need_no_window(app):
    class Gone:  # a window that never answers
        def after(self, *_):
            pass

    app.root = Gone()
    stopped = run(app, "ctl.run", name="loop.agnostic.stop", confirm=True)
    assert stopped["ok"] is True, stopped
    again = run(app, "ctl.run", name="loop.agnostic.resume", confirm=True)
    assert again["ok"] is True
    hung = run(app, "ctl.run", name="window.update")  # needs the window, which is hung
    assert hung["error"] == "launcher_ui_timeout" and "diag.emergency" in hung["hint"]


def test_pulse_threads_and_emergency_on_a_hung_window(app):
    class Gone:
        def after(self, *_):
            pass

    app.root = Gone()
    pulse = run(app, "diag.pulse", timeout=0.2)
    assert pulse["ui_responsive"] is False and pulse["error"] == "launcher_ui_timeout"
    threads = run(app, "diag.threads")["threads"]
    assert any(t["main"] and t["stack"] for t in threads)
    out = run(app, "diag.emergency", timeout=0.2)
    assert out["ok"] and out["pulse"]["ui_responsive"] is False and "not answering" in out["hint"]
    assert "panels" not in out and out["threads"] and out["control"]["mode"] == "full"


def test_emergency_summarises_panels_when_the_window_answers(app):
    out = run(app, "diag.emergency")
    assert out["pulse"]["ui_responsive"] is True
    assert out["panels"]["app"]["ok"] and out["panels"]["loops"]["ok"]


def test_diag_config_has_no_secret_and_every_part_reads_a_bare_app(app):
    data = ui_diag.run(app, {"name": "app.config"})["data"]
    assert data["api_token"] == "[redacted]" and data["active_project"]
    everything = ui_diag.run(app, {"name": "all"})["parts"]
    broken = {name: part["error"] for name, part in everything.items() if not part["ok"]}
    assert not broken, broken
    flat = str(everything)
    assert "s3cret-value" not in flat


def test_dynamic_and_new_parts(app):
    ui_diag.register_dynamic("zz.rows", lambda a: ["a", "b"], lambda a, tail: {"tail": tail}, "rows")
    try:
        assert {"zz.rows", "zz.rows.a", "zz.rows.b"} <= set(ui_diag.names(app))
        assert ui_diag.run(app, {"name": "zz.rows.b"})["data"] == {"tail": "b"}
        assert ui_diag.run(app, {"name": "zz.rows"})["children"] == ["zz.rows.a", "zz.rows.b"]
    finally:
        ui_diag.unregister("zz.rows")


def test_a_later_feature_adds_a_control(app):
    @ui_ctl.control("zz.ping", "safe", "test")
    def _ping(a, args):
        return {"ok": True, "echo": args.get("x")}

    try:
        assert run(app, "ctl.run", name="zz.ping", arguments={"x": 1})["echo"] == 1
        assert run(app, "ctl.run", name="zz.ping", x=2)["echo"] == 2
    finally:
        ui_ctl.CONTROLS.pop("zz.ping")
    with pytest.raises(ValueError):
        ui_ctl.control("zz.bad", "reckless", "x")


def test_scrub_hides_keys_and_key_shaped_values(monkeypatch):
    from hive_planner.launcher.ui_diag import scrub

    out = scrub({"a": {"openai_api_key": "x", "passwd": "z", "credentials": "c", "cookie": "k", "private_key": "p", "n": 1},
                 "l": ["Bearer abc123", "sk-ant-api03-abcdefghijklmnop", "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "fine"]})
    assert out["a"] == {"openai_api_key": "[redacted]", "passwd": "[redacted]", "credentials": "[redacted]",
                        "cookie": "[redacted]", "private_key": "[redacted]", "n": 1}
    assert out["l"] == ["Bearer [redacted]", "[redacted]", "[redacted]", "fine"]
    monkeypatch.setenv("HIVE_UI_TEST_FLAG", "on")
    monkeypatch.setenv("HIVE_UI_TEST_TOKEN", "hunter2")
    rows = {r["name"]: r["value"] for r in ui_diag.run(SimpleNamespace(root=None), {"name": "app.env"})["data"]["vars"]}
    assert rows["HIVE_UI_TEST_FLAG"] == "on" and rows["HIVE_UI_TEST_TOKEN"] == "[redacted]"


def test_emergency_works_before_anything_listed_the_parts(app, monkeypatch):
    """A fresh launcher: the first call may be the emergency route, which reads parts directly."""
    monkeypatch.setattr(ui_diag, "_providers", {})
    monkeypatch.setattr(ui_diag, "_dynamic", {})
    monkeypatch.setattr(ui_diag, "_builtins_done", False)
    panels = run(app, "diag.emergency")["panels"]
    assert all(part["ok"] for part in panels.values()), panels


def test_parts_register_once_under_threads(monkeypatch):
    import threading

    monkeypatch.setattr(ui_diag, "_providers", {})
    monkeypatch.setattr(ui_diag, "_dynamic", {})
    monkeypatch.setattr(ui_diag, "_builtins_done", False)
    seen = []
    gate = threading.Barrier(8)

    def look():
        gate.wait()
        seen.append(len(ui_diag.names()))

    threads = [threading.Thread(target=look) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(set(seen)) == 1 and seen[0] > 20, seen


def test_only_a_real_true_confirms_and_bad_arguments_are_harmless(app):
    for loose in ("false", "yes", 1, "true", [1]):
        assert run(app, "ctl.run", name="bg.cancel", confirm=loose)["error"] == "confirm_required", loose
    assert run(app, "ctl.mode", mode="safe")["ok"]
    assert run(app, "ctl.mode", mode="full", confirm="true")["error"] == "confirm_required"
    assert run(app, "ctl.mode", mode="full", confirm=True)["ok"]
    assert run(app, "ctl.run", name="tab.select", arguments="not a dict")["ok"] is False  # no notebook, no crash
    assert run(app, "ctl.run", name=None)["error"] == "no_such_control"
    assert run(app, "ctl.run", name=["a"])["error"] == "no_such_control"
    assert run(app, "ctl.log", limit="many")["ok"] is True


def test_controls_cross_to_a_real_window_thread_and_pulse_sees_a_hang(tmp_path):
    """The HTTP handler runs on its own thread; a ui control must hop to the Tk thread, and a blocked Tk thread
    must show as not responsive while the off-UI routes still answer. The window runs its mainloop, as it does live."""
    import threading
    import time
    import tkinter as tk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    app = SimpleNamespace(root=root, config=SimpleNamespace(active_project=str(tmp_path)))
    seen: dict = {}
    ui_ctl.control("zz.where", "safe", "test")(
        lambda a, args: {"ok": True, "thread": threading.current_thread().name})

    def caller() -> None:  # plays the HTTP handler thread
        try:
            seen["ui"] = run(app, "ctl.run", name="window.update")
            seen["where"] = run(app, "ctl.run", name="zz.where")
            root.after(0, lambda: time.sleep(1.5))  # the window goes dead for 1.5 s
            time.sleep(0.2)
            seen["pulse"] = run(app, "diag.pulse", timeout=0.4)
            seen["threads"] = run(app, "diag.threads")  # answered while the window was not
        finally:
            time.sleep(1.5)
            root.after(0, root.quit)

    thread = threading.Thread(target=caller)
    try:
        root.after(100, thread.start)
        root.after(20000, root.quit)  # never hang the suite
        root.mainloop()
        thread.join(5)
    finally:
        ui_ctl.CONTROLS.pop("zz.where", None)
        root.destroy()
    assert seen["ui"].get("ok") is True, seen["ui"]
    assert seen["where"]["thread"] == threading.main_thread().name  # it ran on the window's thread
    assert seen["pulse"]["ui_responsive"] is False
    assert seen["pulse"]["latency_ms"] < 1100, seen["pulse"]  # it gave up at its own timeout, not when the window woke
    assert seen["threads"]["threads"]


def test_voice_parts_never_probe_the_bridge(app):
    """bridge_running() opens a socket and deletes a bridge's endpoint and token when it does not answer yet."""
    class Ctrl:
        def bridge_running(self):
            raise AssertionError("a read-only look probed the bridge")

        def _paths(self):
            return None

        def project_root(self):
            return None

        def _config_state(self):
            return None, "no config"

        def gpu_prefs(self):
            return SimpleNamespace(keep_voice_ready=True)

        def gpu_state(self):
            return None

        def _call_is_live(self):
            return False

    app.voice_controller = Ctrl()
    for part in ("voice", "voice.gpu"):
        out = ui_diag.run(app, {"name": part})
        assert out["ok"], out
    assert ui_diag.run(app, {"name": "voice"})["data"]["config_error"] == "no config"
