"""Named controls of the launcher for an agent (MCP) to use in an emergency: `ctl.run {name, arguments, confirm}`.

`ui.click` and `ui.set` press whatever is on screen. This is the other half: the levers a person would reach for when
something is stuck, each with a name, a risk and a note, that work on the app's own state and not on its pixels.

    @control("controls.unstick", "guarded", "Clear a stuck Busy flag", ui=True)
    def _unstick(app, args): ...

Risk:   safe     reversible, touches the view or a setting that only changes how the app looks or lists
        guarded  changes what runs or what is saved: needs `confirm: true`
Mode (`ctl.mode`, or env HIVE_UI_CONTROL at start): read_only refuses every control; safe allows safe ones only;
full (the default) also allows guarded ones with `confirm`. Lowering the mode never asks; raising to full does.
`ui=False` controls run on the control plane's own thread, so they work while the window is hung. Every control that
is tried, refused or run is written to a log (`ctl.log`, and the diagnostic `app.ctl`) with its arguments redacted.
A control never starts a speech child, sends a chat message, merges or deletes files.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Callable

MODES = ("read_only", "safe", "full")
Fn = Callable[[Any, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class Control:
    name: str
    risk: str  # "safe" | "guarded"
    about: str
    fn: Fn
    ui: bool = True  # False: runs on the caller's thread (no Tk), so it works with a hung window
    args: str = ""


CONTROLS: dict[str, Control] = {}
_lock = threading.Lock()
_log: deque[dict[str, Any]] = deque(maxlen=200)
_mode = {"value": os.environ.get("HIVE_UI_CONTROL", "full") if os.environ.get("HIVE_UI_CONTROL", "full") in MODES else "full"}
UI_TIMEOUT_S = 15.0


def control(name: str, risk: str, about: str, *, ui: bool = True, args: str = "") -> Callable[[Fn], Fn]:
    """Register a control. A later feature adds its own the same way; `ctl.list` shows it at once."""
    if risk not in ("safe", "guarded"):
        raise ValueError(f"risk must be safe or guarded, not {risk!r}")

    def add(fn: Fn) -> Fn:
        CONTROLS[name.strip().lower()] = Control(name.strip().lower(), risk, about, fn, ui, args)
        return fn

    return add


def mode() -> str:
    return _mode["value"]


def set_mode(value: str, confirm: bool = False) -> dict[str, Any]:
    if value not in MODES:
        return {"ok": False, "error": f"mode must be one of {', '.join(MODES)}"}
    if MODES.index(value) > MODES.index(_mode["value"]) and not confirm:
        return {"ok": False, "error": "confirm_required", "would": f"raise the control mode to {value}"}
    _mode["value"] = value
    _record("ctl.mode", {"mode": value}, {"ok": True})
    return {"ok": True, "mode": value}


def _record(name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
    from hive_planner.launcher.ui_diag import scrub

    with _lock:
        _log.append({"n": (_log[-1]["n"] + 1) if _log else 1, "at": time.strftime("%H:%M:%S"), "name": name,
                     "args": scrub(args), "ok": bool(result.get("ok")),
                     "error": str(result.get("error") or "")[:300] or None})


def log_rows(limit: int = 50) -> list[dict[str, Any]]:
    try:
        count = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        count = 50
    with _lock:
        return list(_log)[-count:]


def listing() -> list[dict[str, Any]]:
    return [{"name": c.name, "risk": c.risk, "about": c.about, "args": c.args, "needs_ui": c.ui}
            for c in sorted(CONTROLS.values(), key=lambda c: c.name)]


def _allowed(item: Control, confirm: bool) -> dict[str, Any] | None:
    current = mode()
    if current == "read_only":
        return {"ok": False, "error": "mode_read_only", "mode": current, "hint": "ctl.mode {mode: 'safe', confirm: true}"}
    if item.risk == "guarded":
        if current != "full":
            return {"ok": False, "error": "mode_forbids_guarded", "mode": current}
        if not confirm:
            return {"ok": False, "error": "confirm_required", "would": item.about, "hint": "pass confirm: true"}
    return None


def run_control(app: Any, name: str, arguments: dict[str, Any], confirm: bool) -> dict[str, Any]:
    from hive_planner.launcher.agent_control import _marshal

    item = CONTROLS.get(str(name).strip().lower())
    if item is None:
        return {"ok": False, "error": "no_such_control", "name": name, "controls": sorted(CONTROLS)}
    refused = _allowed(item, confirm)
    if refused is not None:
        _record(item.name, arguments, refused)
        return refused
    def work() -> dict[str, Any]:
        try:
            out = item.fn(app, arguments)
        except Exception as exc:  # noqa: BLE001 - the report is the point
            out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return out if isinstance(out, dict) else {"ok": True, "result": out}

    result = _marshal(app, work, UI_TIMEOUT_S) if item.ui else work()
    if result.get("error") == "launcher_ui_timeout":
        result["hint"] = "The window is not answering. Use diag.emergency, or a control with needs_ui false."
    _record(item.name, arguments, result)
    return {**result, "control": item.name, "risk": item.risk}


def run_action(app: Any, action: str, args: dict[str, Any]) -> dict[str, Any]:
    """The `ctl.*` actions of the control plane."""
    if action == "ctl.list":
        return {"ok": True, "mode": mode(), "modes": list(MODES), "controls": listing()}
    if action == "ctl.log":
        return {"ok": True, "log": log_rows(args.get("limit") or 50)}
    if action == "ctl.mode":
        if args.get("mode") is None:
            return {"ok": True, "mode": mode(), "modes": list(MODES)}
        return set_mode(str(args["mode"]), args.get("confirm") is True)
    if action == "ctl.run":
        arguments = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
        flat = {k: v for k, v in args.items() if k not in ("name", "arguments", "confirm")}
        return run_control(app, str(args.get("name") or ""), {**flat, **arguments}, args.get("confirm") is True)  # only a real true confirms
    return {"ok": False, "error": "agent_action_unknown", "action": action}


# -- helpers ----------------------------------------------------------------------------------------------------


def _deck(app: Any) -> Any:
    deck = getattr(app, "_controls_deck", None)
    if deck is None:
        raise RuntimeError("the Controls tab is not built")
    return deck


def _block(app: Any, args: dict[str, Any]) -> Any:
    deck = _deck(app)
    try:
        index = int(args.get("index", 0))
    except (TypeError, ValueError):
        raise RuntimeError("index must be a whole number") from None
    if not 0 <= index < len(deck.blocks):
        raise RuntimeError(f"no block {index}: there are {len(deck.blocks)}")
    return deck.blocks[index]


def _project(app: Any) -> Path:
    raw = getattr(getattr(app, "config", None), "active_project", "")
    if not raw:
        raise RuntimeError("no project is linked")
    return Path(raw)


# -- safe controls ----------------------------------------------------------------------------------------------


@control("window.raise", "safe", "Bring the window to the front")
def _raise(app, args):
    root = app.root
    root.deiconify()
    root.lift()
    root.focus_force()
    return {"ok": True}


@control("window.update", "safe", "Run pending paints and idle tasks (a window that did not redraw)")
def _update(app, args):
    app.root.update_idletasks()
    return {"ok": True}


@control("tab.select", "safe", "Open a dashboard tab", args="name")
def _tab(app, args):
    from hive_planner.launcher import ui_probe

    return ui_probe.select_tab(app, args)


@control("controls.refresh", "safe", "Re-read the project, rebuild the blocks if it changed, redraw")
def _controls_refresh(app, args):
    _deck(app).sync()
    return {"ok": True}


@control("controls.refresh_chats", "safe", "Look for chats again", args="ides (bool, also scan IDE windows)")
def _controls_chats(app, args):
    deck = _deck(app)
    deck.refresh_chats(ides=bool(args.get("ides")))
    deck.draw()
    return {"ok": True, "chat": deck.chat_label}


@control("controls.fold", "safe", "Fold or unfold a loop block", args="index, folded (omit to toggle)")
def _fold(app, args):
    block = _block(app, args)
    if args.get("folded") is None or bool(args["folded"]) != block.folded:
        block.toggle_fold()
    return {"ok": True, "folded": block.folded}


_SETTABLE = ("rounds", "fixes", "feature", "team", "where", "focus", "loops", "pause")


@control("controls.set", "safe", "Set one setting of a loop block (checked as a saved combination is)",
         args=f"index, setting ({', '.join(_SETTABLE)}), value")
def _set(app, args):
    block = _block(app, args)
    key = str(args.get("setting") or "")
    if key not in _SETTABLE:
        return {"ok": False, "error": f"setting must be one of {', '.join(_SETTABLE)}"}
    if args.get("value") is None:
        return {"ok": False, "error": "value is required"}
    current = getattr(block.panel, key)
    try:
        value = type(current)(args.get("value"))
    except (TypeError, ValueError):
        return {"ok": False, "error": f"{key} takes a {type(current).__name__}"}
    block.panel.apply({key: value})
    if getattr(block.panel, key) != value:
        return {"ok": False, "error": f"{value!r} is not allowed for {key}", "kept": current}
    block._changed()
    return {"ok": True, key: value}


@control("controls.clear_message", "safe", "Empty the Controls message line and a block's message", args="index (optional)")
def _clear_message(app, args):
    deck = _deck(app)
    deck.message.set("")
    if args.get("index") is not None:
        block = _block(app, args)
        block.message.set("")
        block.outcome.set("")
    return {"ok": True}


@control("home.refresh", "safe", "Redraw the Home tab from the saved settings")
def _home_refresh(app, args):
    app._soft_refresh_dashboard(reload_config=True)
    return {"ok": True}


@control("pager.refresh", "safe", "Poll the pager now")
def _pager_refresh(app, args):
    panel = getattr(app, "_pager_panel", None)
    if panel is None:
        raise RuntimeError("the pager panel is not built")
    panel.refresh(force=True)
    return {"ok": True}


@control("diag.clear", "safe", "Empty the recorded dialogs and callback errors")
def _diag_clear(app, args):
    from hive_planner.launcher import ui_probe

    ui_probe.dialogs({"clear": True})
    ui_probe.errors({"clear": True})
    return {"ok": True}


# -- guarded controls -------------------------------------------------------------------------------------------


@control("controls.unstick", "guarded", "Clear a Busy flag that a lost background job left set, and redraw")
def _unstick(app, args):
    deck = _deck(app)
    was = deck.busy
    deck.busy = False
    deck.draw()
    return {"ok": True, "was_busy": was}


@control("controls.stop", "guarded", "Stop the step list after the open step (the Stop button)", args="index")
def _stop(app, args):
    block = _block(app, args)
    block.stop()
    return {"ok": True, "message": block.message.get()}


@control("controls.add_block", "guarded", "Add a loop block", args="mode (steps, bugs, spec, light)")
def _add_block(app, args):
    from hive_planner.launcher import controls_cards as cards

    mode_name = str(args.get("mode") or "steps")
    if mode_name not in cards.MODES:
        return {"ok": False, "error": f"mode must be one of {', '.join(cards.MODES)}"}
    block = _deck(app).add_block(mode_name)
    return {"ok": block is not None, "error": None if block else "busy or no project", "blocks": len(_deck(app).blocks)}


@control("controls.remove_block", "guarded", "Remove a loop block (refused for the block that holds the only Stop)", args="index")
def _remove_block(app, args):
    deck, block = _deck(app), _block(app, args)
    before = len(deck.blocks)
    deck.remove_block(block)
    return {"ok": len(deck.blocks) < before, "error": None if len(deck.blocks) < before else block.message.get() or "kept",
            "blocks": len(deck.blocks)}


@control("controls.pick_chat", "guarded", "Choose the chat the loops send to", args="session (a choice from controls.chat), label")
def _pick_chat(app, args):
    deck = _deck(app)
    label = str(args.get("label") or "")
    session = str(args.get("session") or deck._targets.get(label, ""))
    if not session:
        return {"ok": False, "error": "unknown chat", "choices": sorted(deck._targets)[:50]}
    deck.pick_chat(session, label or session)
    return {"ok": True, "chat": deck.chat_label}


@control("project.activate", "guarded", "Make a recent project the active one", args="path (one of home.projects recent)")
def _activate(app, args):
    from hive_planner.launcher.config import normalize_project_path, save_config

    want = normalize_project_path(str(args.get("path") or ""))
    config = app.config
    match = next((p for p in config.recent_projects if normalize_project_path(p) == want), None)
    if match is None:
        return {"ok": False, "error": "not a recent project", "recent": list(config.recent_projects)[:50]}
    if not Path(match).exists():
        return {"ok": False, "error": "folder is gone", "path": match}
    config.add_recent_project(Path(match))
    save_config(config)
    app._soft_refresh_dashboard(reload_config=True)
    return {"ok": True, "active": config.active_project}


_CONFIG_KEYS: dict[str, type] = {"home_arrange_enabled": bool, "touch_keep_focus": bool, "voice_panel_width": int}


@control("config.set", "guarded", "Change one saved setting that only affects layout",
         args=f"key ({', '.join(_CONFIG_KEYS)}), value")
def _config_set(app, args):
    from hive_planner.launcher.config import save_config

    key, raw = str(args.get("key") or ""), args.get("value")
    kind = _CONFIG_KEYS.get(key)
    if kind is None:
        return {"ok": False, "error": f"key must be one of {', '.join(_CONFIG_KEYS)}"}
    if kind is bool:
        if isinstance(raw, str):
            raw = raw.strip().lower() in ("1", "true", "yes", "on")
        value: Any = bool(raw)
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"{key} takes a whole number"}
        if value < 0:
            return {"ok": False, "error": f"{key} cannot be negative"}
    old = getattr(app.config, key)
    setattr(app.config, key, value)
    save_config(app.config)
    app._soft_refresh_dashboard(reload_config=True)
    return {"ok": True, "key": key, "old": old, "new": value}


@control("voice.release_gpus", "guarded", "Unload the voice models to free the GPUs (not during a call)")
def _release_gpus(app, args):
    ok, message = app.voice_controller.release_gpus()
    return {"ok": bool(ok), "message": message}


@control("bg.cancel", "guarded", "Drop the results of every background job now running (they finish, unseen)")
def _bg_cancel(app, args):
    before = app._bg_generation
    app._bg_generation = before + 1
    app._python_scan_active = False
    return {"ok": True, "generation": app._bg_generation}


@control("loop.agnostic.stop", "guarded", "Begin no more steps of the step list (file state; works with a hung window)",
         ui=False, args="abandon (bool, also pause the open step)")
def _loop_stop(app, args):
    from hive_planner import agnostic_loop

    payload, _code = agnostic_loop.stop(_project(app), abandon=bool(args.get("abandon")))
    return payload


@control("loop.agnostic.resume", "guarded", "Allow a stopped step list to go on (file state; works with a hung window)", ui=False)
def _loop_resume(app, args):
    from hive_planner import agnostic_loop

    payload, _code = agnostic_loop.resume(_project(app))
    return payload
