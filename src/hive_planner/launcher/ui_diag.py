"""Nested, read-only diagnostics of the launcher, reached through the `ui.diag` action (and so MCP).

`ui_probe` looks at widgets. This looks at what the app *knows*: the Controls deck and each loop block, the Home
groups, log and project list, the Projects tab, the voice and pager panels, the resize scheduler, the background
work counter, the config (secrets removed), the loops on disk, the control plane itself. A panel or a later feature
adds its own part with `register`; a part whose children come and go (one per loop block) uses `register_dynamic`:

    ui_diag.register("settings.voice", lambda app: {"muted": app.voice_controller.muted}, "Voice settings")

Names are dotted: `controls` has the children `controls.chat`, `controls.blocks` and `controls.block.<n>`. Asking
for a name returns its own data and the names below it; `deep` returns the data of every child as well; the name
`all` is every top-level part. A provider that raises is reported as that part's error, so one broken panel does
not hide the rest. Providers only read: nothing here presses, sets or starts anything. Everything that leaves goes
through `scrub`, so a key or token in a setting never does.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any
from collections.abc import Callable

Provider = Callable[[Any], dict[str, Any]]
Lister = Callable[[Any], list[str]]
Getter = Callable[[Any, str], dict[str, Any]]

_lock = threading.Lock()
_providers: dict[str, tuple[Provider, str]] = {}
_dynamic: dict[str, tuple[Lister, Getter, str]] = {}  # prefix -> (the tails now, the data of one tail)
_MAX_ROWS = 50
_STARTED = time.time()
_builtins_done = False


_SECRET_KEY = re.compile(r"(token|authorization|api[_-]?key|secret|passw|credential|cookie|private[_-]?key|bearer)", re.I)
_SECRET_VALUE = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})")


def scrub(value: Any) -> Any:
    """Nothing secret leaves: a key that names one keeps its place but not its value, and a value that looks like a
    key (sk-..., ghp_..., Bearer ...) is cut. Stricter than inspect_ring.redact_obj, which drops whole keys and
    knows fewer shapes, and which also drops every key that starts HIVE_."""
    from hive_planner.launcher.inspect_ring import redact_text

    if isinstance(value, dict):
        return {str(k): "[redacted]" if _SECRET_KEY.search(str(k)) else scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub("[redacted]", redact_text(value))
    return value


def _key(name: object) -> str:
    key = str(name).strip().lower().strip(".")
    if not key or any(not part for part in key.split(".")):
        raise ValueError(f"bad diagnostic name {name!r}")
    return key


def register(name: str, provider: Provider, about: str = "") -> None:
    """Add (or replace) the diagnostic for `name`. The provider gets the launcher app and returns plain data."""
    with _lock:
        _providers[_key(name)] = (provider, about)


def register_dynamic(prefix: str, lister: Lister, getter: Getter, about: str = "") -> None:
    """`prefix.<tail>` for every tail `lister(app)` gives now; `getter(app, tail)` is that part's data."""
    with _lock:
        _dynamic[_key(prefix)] = (lister, getter, about)


def unregister(name: str) -> None:
    with _lock:
        _providers.pop(str(name).strip().lower(), None)
        _dynamic.pop(str(name).strip().lower(), None)


def names(app: Any = None) -> list[str]:
    """Every part now. The dynamic ones need the app to say which tails exist."""
    _ensure_builtins()
    with _lock:
        out = set(_providers)
        dynamic = dict(_dynamic)
    for prefix, (lister, _getter, _about) in dynamic.items():
        out.add(prefix)  # the prefix itself lists its tails
        if app is not None:
            try:
                out.update(f"{prefix}.{tail}" for tail in lister(app)[:_MAX_ROWS])
            except Exception:  # noqa: BLE001 - a lister that fails shows no tails
                pass
    return sorted(out)


def _children(app: Any, name: str, every: list[str]) -> list[str]:
    prefix = name + "."
    return [n for n in every if n.startswith(prefix) and "." not in n[len(prefix):]]


def _about(name: str) -> str:
    with _lock:
        if name in _providers:
            return _providers[name][1]
        if name in _dynamic:
            return _dynamic[name][2]
        head = name.rsplit(".", 1)[0]
        return _dynamic[head][2] if head in _dynamic else ""


def _call(app: Any, name: str) -> dict[str, Any]:
    _ensure_builtins()  # a caller may come here before anything listed the names (the emergency route does)
    with _lock:
        found = _providers.get(name)
        head, _, tail = name.rpartition(".")
        dyn = _dynamic.get(head) if found is None else None
    try:
        if found is not None:
            data = found[0](app)
        elif dyn is not None:
            data = dyn[1](app, tail)
        elif name in _dynamic:
            data = {"tails": _dynamic[name][0](app)}
        else:
            return {"ok": False, "name": name, "error": "no_such_diag"}
    except Exception as exc:  # noqa: BLE001 - a broken panel is the finding, not a reason to stop
        return {"ok": False, "name": name, "about": _about(name), "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "name": name, "about": _about(name), "data": scrub(data)}


def _collect(app: Any, name: str, deep: bool, every: list[str]) -> dict[str, Any]:
    out = _call(app, name)
    kids = _children(app, name, every)
    if kids:
        out["children"] = {k: _collect(app, k, True, every) for k in kids} if deep else kids
    return out


def run(app: Any, args: dict[str, Any]) -> dict[str, Any]:
    """`ui.diag`: no `name` lists every name; `name` returns that part; `deep` includes everything below it."""
    every = names(app)
    want = str(args.get("name") or "").strip().lower()
    if not want:
        return {"ok": True, "count": len(every), "names": {n: _about(n) for n in every}}
    if want == "all":
        tops = [n for n in every if "." not in n]
        return {"ok": True, "name": "all", "parts": {n: _collect(app, n, True, every) for n in tops}}
    if want not in every:
        near = [n for n in every if n.startswith(want.split(".")[0])]
        return {"ok": False, "error": "no_such_diag", "name": want, "names": near or every}
    return _collect(app, want, bool(args.get("deep")), every)


# -- helpers for the parts --------------------------------------------------------------------------------------


def _path_row(raw: object) -> dict[str, Any]:
    text = str(raw or "")
    try:
        exists = bool(text) and Path(text).exists()
    except OSError:
        exists = False
    return {"path": text, "exists": exists}


def _config(app: Any) -> Any:
    return getattr(app, "config", None)


def _selected_tab(app: Any) -> str | None:
    notebook = getattr(app, "notebook", None)
    try:
        return str(notebook.tab(notebook.select(), "text")) if notebook is not None else None
    except Exception:  # noqa: BLE001
        return None


def _project_root(app: Any) -> Path | None:
    raw = getattr(_config(app), "active_project", "")
    return Path(raw) if raw else None


def _deck(app: Any) -> Any:
    return getattr(app, "_controls_deck", None)


def _plain(target: Any) -> dict[str, Any]:
    """Text, numbers and flags among the attributes of `target` (and the value of a Tk variable)."""
    import tkinter as tk

    out: dict[str, Any] = {}
    for key in dir(target):
        if key.startswith("__"):
            continue
        try:
            value = getattr(target, key)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(value, (tk.StringVar, tk.IntVar, tk.BooleanVar, tk.DoubleVar)):
            try:
                value = value.get()
            except tk.TclError:
                continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[key] = value[:600] if isinstance(value, str) else value
    return out


# -- app, process, control plane ---------------------------------------------------------------------------------


def _app(app: Any) -> dict[str, Any]:
    root = getattr(app, "root", None)
    row: dict[str, Any] = {"pid": os.getpid(), "python": sys.version.split()[0], "uptime_s": round(time.time() - _STARTED),
                           "selected_tab": _selected_tab(app), "threads": threading.active_count(),
                           "frozen": bool(getattr(sys, "frozen", False)), "bg_generation": getattr(app, "_bg_generation", None)}
    try:
        row.update(geometry=root.winfo_geometry(), state=root.state(), screen=[root.winfo_screenwidth(), root.winfo_screenheight()])
    except Exception:  # noqa: BLE001 - a destroyed window has none
        row["window"] = "gone"
    return row


def _app_process(app: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"pid": os.getpid(), "cwd": os.getcwd(), "argv0": sys.argv[0] if sys.argv else ""}
    try:
        import psutil  # optional

        proc = psutil.Process()
        row.update(rss_mb=round(proc.memory_info().rss / 1e6), cpu_percent=proc.cpu_percent(interval=None),
                   handles=getattr(proc, "num_handles", lambda: None)(), children=[c.pid for c in proc.children()][:20])
    except Exception:  # noqa: BLE001 - no psutil, or no access: the rest still helps
        pass
    return row


def _app_env(app: Any) -> dict[str, Any]:
    # a list of rows: a dict keyed HIVE_... would read as secret names, and a secret's value is cut by scrub
    return {"vars": [{"name": k, "value": "[redacted]" if _SECRET_KEY.search(k) else v}
                     for k, v in sorted(os.environ.items()) if k.upper().startswith("HIVE_")]}


def _app_control_plane(app: Any) -> dict[str, Any]:
    from hive_planner.launcher import agent_control, ui_ctl

    server = getattr(app, "_agent_control", None)
    return {"port": getattr(server, "port", None), "pid": getattr(server, "pid", None),
            "hive_root": str(getattr(server, "hive_root", "")), "actions": sorted(agent_control.ACTIONS),
            "control_mode": ui_ctl.mode(), "controls": len(ui_ctl.CONTROLS)}


def _app_threads(app: Any) -> dict[str, Any]:
    return {"threads": thread_dump(depth=4)}


def thread_dump(depth: int = 6) -> list[dict[str, Any]]:
    """Every Python thread with the top of its stack. Needs no Tk, so it works while the window is hung."""
    frames, rows = sys._current_frames(), []
    main = threading.main_thread().ident
    for thread in threading.enumerate():
        frame, stack = frames.get(thread.ident), []
        while frame is not None and len(stack) < depth:
            code = frame.f_code
            stack.append(f"{Path(code.co_filename).name}:{frame.f_lineno} {code.co_name}")
            frame = frame.f_back
        rows.append({"name": thread.name, "id": thread.ident, "daemon": thread.daemon, "main": thread.ident == main,
                     "stack": stack})
    return rows


def _app_config(app: Any) -> dict[str, Any]:
    from dataclasses import asdict, is_dataclass

    config = _config(app)
    if config is None:
        return {"built": False}
    data = asdict(config) if is_dataclass(config) else _plain(config)
    for key, value in list(data.items()):
        if isinstance(value, list) and len(value) > _MAX_ROWS:
            data[key] = value[:_MAX_ROWS] + [f"… {len(value) - _MAX_ROWS} more"]
    return data


def _app_background(app: Any) -> dict[str, Any]:
    return {"generation": getattr(app, "_bg_generation", None), "python_scan_active": getattr(app, "_python_scan_active", None),
            "wizard_step": getattr(app, "_wizard_step", None)}


def _app_inspect(app: Any) -> dict[str, Any]:
    from hive_planner.launcher.inspect_ring import GUI_RING, MCP_RING

    return {"gui": GUI_RING.counts(), "mcp": MCP_RING.counts(), "gui_newest": GUI_RING.newest()}


def _app_widgets(app: Any) -> dict[str, Any]:
    """Widget counts per region: a number that only grows is a leak."""
    from hive_planner.launcher import ui_probe

    out: dict[str, Any] = {}
    for name, widget in ui_probe.regions(app).items():
        try:
            out[name] = sum(1 for _ in ui_probe._walk(widget))
        except Exception:  # noqa: BLE001
            out[name] = None
    return out


def _app_dialogs(app: Any) -> dict[str, Any]:
    from hive_planner.launcher import ui_probe

    return ui_probe.dialogs({})


def _app_errors(app: Any) -> dict[str, Any]:
    from hive_planner.launcher import ui_probe

    return ui_probe.errors({})


def _app_resize(app: Any) -> dict[str, Any]:
    scheduler = getattr(app, "_resize_scheduler", None)
    if scheduler is None:
        return {"built": False}
    return {"pending": {k: {"deadline_ms": v.deadline_ms, "held": v.held} for k, v in scheduler._pending.items()},
            "last_ran": scheduler._last_ran, "budget_ms": scheduler.budget_ms, "hitch_limit_ms": scheduler.hitch_limit_ms,
            "in_chunk": getattr(app, "_resize_in_chunk", None), "pump_armed": getattr(app, "_resize_pump_job", None) is not None,
            "slots": len(getattr(app, "_resize_slots", {}) or {})}


def _app_ctl(app: Any) -> dict[str, Any]:
    from hive_planner.launcher import ui_ctl

    return {"mode": ui_ctl.mode(), "recent": ui_ctl.log_rows(20)}


# -- Controls ---------------------------------------------------------------------------------------------------


def _controls(app: Any) -> dict[str, Any]:
    deck = _deck(app)
    if deck is None:
        return {"built": False}
    root = deck.root_path()
    return {"built": True, "project": str(root) if root else None, "blocks": len(deck.blocks), "busy": deck.busy,
            "message": deck.message.get(), "last_line": getattr(getattr(app, "controls_last", None), "get", lambda: None)(),
            "ran": {kind: deck.blocks.index(b) if b in deck.blocks else None for kind, b in deck.ran.items()},
            "selected_tab": _selected_tab(app)}


def _controls_chat(app: Any) -> dict[str, Any]:
    deck = _deck(app)
    if deck is None:
        return {"built": False}
    return {"chat": deck.chat, "label": deck.chat_label, "guessed": deck.guessed, "choices": sorted(deck._targets)[:_MAX_ROWS]}


def _block_row(deck: Any, index: int, block: Any, root: Path | None) -> dict[str, Any]:
    from hive_planner.launcher import controls_cards as cards

    row: dict[str, Any] = {"index": index, "mode": block.panel.mode, "folded": block.folded, "saved_name": block.saved_name,
                           "combination": block.panel.combination(), "missing": block.panel.missing(),
                           "message": block.message.get(), "outcome": block.outcome.get(),
                           "owns_run": bool(root and deck.owner(root, block.panel.mode) is block),
                           "run_buttons": [{"text": str(b.cget("text")), "state": str(b.cget("state"))}
                                           for b in block.run_buttons if b.winfo_exists()]}
    if root is not None:
        try:
            row["status"] = vars(cards.status(root, block.panel))
            row["set_up"] = cards.is_set_up(root, block.panel.mode)
        except Exception as exc:  # noqa: BLE001
            row["status_error"] = f"{type(exc).__name__}: {exc}"
    return row


def _controls_blocks(app: Any) -> dict[str, Any]:
    deck = _deck(app)
    if deck is None:
        return {"built": False}
    root = deck.root_path()
    return {"count": len(deck.blocks), "blocks": [_block_row(deck, i, b, root) for i, b in enumerate(deck.blocks[:_MAX_ROWS])]}


def _block_tails(app: Any) -> list[str]:
    deck = _deck(app)
    return [str(i) for i in range(len(deck.blocks))] if deck is not None else []


def _block_one(app: Any, tail: str) -> dict[str, Any]:
    deck = _deck(app)
    index = int(tail)
    if deck is None or not 0 <= index < len(deck.blocks):
        return {"error": "no_such_block", "blocks": len(deck.blocks) if deck is not None else 0}
    return _block_row(deck, index, deck.blocks[index], deck.root_path())


# -- Home, projects, loops --------------------------------------------------------------------------------------


def _home(app: Any) -> dict[str, Any]:
    config = _config(app)
    return {"active_project": _path_row(getattr(config, "active_project", "")), "selected_tab": _selected_tab(app),
            "touch_mode": getattr(config, "touch_mode", None), "arrange": getattr(config, "home_arrange_enabled", None)}


def _home_groups(app: Any) -> dict[str, Any]:
    from hive_planner.launcher.home_groups import normalize_home_groups

    raw = getattr(_config(app), "home_action_groups", None)
    groups = normalize_home_groups(raw)
    return {"groups": [{"id": g["id"], "title": g["title"], "actions": g["actions"]} for g in groups],
            "stored_differs": raw is not None and raw != groups}  # True: the stored layout needed repair


def _home_projects(app: Any) -> dict[str, Any]:
    config = _config(app)
    recent = [_path_row(p) for p in (getattr(config, "recent_projects", None) or [])[:_MAX_ROWS]]
    return {"active": _path_row(getattr(config, "active_project", "")), "recent": recent,
            "missing": [r["path"] for r in recent if not r["exists"]]}


def _home_log(app: Any) -> dict[str, Any]:
    history = list(getattr(app, "_home_log_history", None) or [])
    return {"lines": len(history), "last": history[-20:], "pending": len(getattr(app, "_pending_home_log", None) or []),
            "ci_target": getattr(app, "_ci_check_target", None), "ci_report": sorted(getattr(app, "_last_ci_report", None) or {})}


def _projects(app: Any) -> dict[str, Any]:
    config = _config(app)
    return {"recent_count": len(getattr(config, "recent_projects", None) or []), "selected_tab": _selected_tab(app),
            "split_built": getattr(app, "projects_split", None) is not None,
            "profiles": dict(list((getattr(config, "project_profiles", None) or {}).items())[:_MAX_ROWS])}


def _project(app: Any) -> dict[str, Any]:
    """What the active project has on disk, by name only: the places the loops and the cartridge need."""
    root = _project_root(app)
    if root is None or not root.is_dir():
        return {"root": _path_row(root), "linked": False}
    marks = {rel: (root / rel).exists() for rel in (".git", "AGENTS.md", ".hive", ".cursor", ".claude", "docs/specs",
                                                      "cartridge", ".hive/bug-hunt", ".hive/implementation-loop", ".hive/pager")}
    return {"root": str(root), "linked": True, "has": marks}


def _loops(app: Any) -> dict[str, Any]:
    from hive_planner.launcher import controls_cards as cards

    root = _project_root(app)
    if root is None or not root.is_dir():
        return {"linked": False}
    out: dict[str, Any] = {}
    for mode in cards.MODES:
        try:
            out[mode] = {"set_up": cards.is_set_up(root, mode), "status": vars(cards.status(root, cards.Panel(mode=mode)))}
        except Exception as exc:  # noqa: BLE001
            out[mode] = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        out["hunt_running"] = cards.hunt_running(root)
        out["step_open"] = cards.step_open(root)
    except Exception as exc:  # noqa: BLE001
        out["hunt_error"] = f"{type(exc).__name__}: {exc}"
    return out


# -- Settings, voice, pager -------------------------------------------------------------------------------------


def _settings(app: Any) -> dict[str, Any]:
    """What the Settings page holds, without free text: switches, spin boxes and drop-downs with their values."""
    from hive_planner.launcher import ui_probe

    region = ui_probe.regions(app).get("settings")
    if region is None:
        return {"built": False}
    counts: dict[str, int] = {}
    fields = []
    for widget in ui_probe._walk(region):
        kind = widget.winfo_class()
        counts[kind] = counts.get(kind, 0) + 1
        if kind in ("Checkbutton", "TCheckbutton", "Spinbox", "TSpinbox", "TCombobox", "Radiobutton", "TRadiobutton") and len(fields) < 120:
            node = ui_probe._node(widget)
            fields.append({k: node.get(k) for k in ("path", "class", "text", "value", "state", "shown")})
    return {"widgets": counts, "fields": fields}


def _bridge_file(ctrl: Any) -> bool | None:
    """Is there a bridge endpoint file? Not `bridge_running()`: that probes a socket on this thread and deletes the
    endpoint and token of a bridge that does not answer yet, which a read-only look must not do."""
    from hive_planner.voice_bridge import bridge_endpoint_path

    paths = ctrl._paths()
    return None if paths is None else bridge_endpoint_path(paths).exists()


def _voice(app: Any) -> dict[str, Any]:
    """Voice settings as the saved config has them. No probe, no call, no file is touched."""
    ctrl = getattr(app, "voice_controller", None)
    if ctrl is None:
        return {"built": False}
    cfg, config_error = ctrl._config_state()
    row: dict[str, Any] = {"project": str(ctrl.project_root() or ""), "config_error": config_error,
                           "bridge_endpoint_file": _bridge_file(ctrl)}
    if cfg is not None:
        row.update(stt_provider=cfg.stt_provider, voice_layer=cfg.voice_layer, audio_enabled=bool(cfg.audio_enabled),
                   edits_enabled=bool(cfg.edits_enabled), input_device=cfg.input_device,
                   interrupt_sensitivity=cfg.interrupt_sensitivity, gpu_index=cfg.gpu_index,
                   mcp_allowlist_servers=sorted(cfg.mcp_allowlist), mcp_timeout_s=float(cfg.mcp_timeout_s))
    return row


def _voice_controller(app: Any) -> dict[str, Any]:
    ctrl = getattr(app, "voice_controller", None)
    return {"built": False} if ctrl is None else {"attributes": _plain(ctrl)}


def _voice_panel(app: Any) -> dict[str, Any]:
    panel = getattr(app, "voice_panel", None)
    if panel is None:
        return {"built": False}
    row: dict[str, Any] = {"attributes": _plain(panel)}
    try:
        row["shown"] = bool(panel.winfo_viewable())
        row["width"] = panel.winfo_width()
    except Exception:  # noqa: BLE001
        pass
    return row


def _voice_gpu(app: Any) -> dict[str, Any]:
    ctrl = getattr(app, "voice_controller", None)
    if ctrl is None:
        return {"built": False}
    prefs = ctrl.gpu_prefs()
    return {"state": ctrl.gpu_state(), "prefs": vars(prefs) if hasattr(prefs, "__dict__") else str(prefs),
            "call_live": ctrl._call_is_live(), "bridge_endpoint_file": _bridge_file(ctrl)}


def _pager(app: Any) -> dict[str, Any]:
    panel = getattr(app, "_pager_panel", None)
    if panel is None:
        return {"built": False}
    return {"attributes": _plain(panel), "folders": list(getattr(_config(app), "pager_folders", []) or [])[:_MAX_ROWS]}


def _pager_org(app: Any) -> dict[str, Any]:
    org = getattr(getattr(app, "_pager_panel", None), "org", None)
    return {"built": False} if org is None else {"attributes": _plain(org)}


_BUILTINS: tuple[tuple[str, Provider, str], ...] = (
    ("app", _app, "Process, window, tab, thread count"),
    ("app.process", _app_process, "Memory, CPU, handles, child processes (psutil if present)"),
    ("app.env", _app_env, "HIVE_* environment variables"),
    ("app.control_plane", _app_control_plane, "The loopback control plane: port, actions, control mode"),
    ("app.threads", _app_threads, "Every thread and the top of its stack"),
    ("app.config", _app_config, "The saved launcher settings, secrets removed"),
    ("app.background", _app_background, "Background-work generation and scans"),
    ("app.inspect", _app_inspect, "Inspect ring counts and the newest trace"),
    ("app.widgets", _app_widgets, "Widget count per region (a number that only grows is a leak)"),
    ("app.dialogs", _app_dialogs, "Dialogs the launcher showed, and the answer policy"),
    ("app.errors", _app_errors, "Exceptions raised in Tk callbacks"),
    ("app.resize", _app_resize, "Resize scheduler: pending units, last chunk, pump"),
    ("app.ctl", _app_ctl, "Control mode and the last controls pressed through MCP"),
    ("controls", _controls, "Controls tab: project, loop blocks, busy, last message"),
    ("controls.chat", _controls_chat, "The chat the loops send to, and the choices"),
    ("controls.blocks", _controls_blocks, "Each loop block: settings, status, Run buttons"),
    ("home", _home, "Home tab: active project"),
    ("home.groups", _home_groups, "Home button groups, and whether the stored layout needed repair"),
    ("home.projects", _home_projects, "Active and recent projects, and which folders are gone"),
    ("home.log", _home_log, "The Home log, pending lines, last CI report"),
    ("projects", _projects, "Projects tab"),
    ("project", _project, "What the active project has on disk, by name"),
    ("loops", _loops, "Each loop kind: set up, status, hunt running, step open"),
    ("settings", _settings, "Settings page: switches, spin boxes, drop-downs and their values"),
    ("voice", _voice, "Voice panel controller status"),
    ("voice.controller", _voice_controller, "Plain attributes of the voice controller"),
    ("voice.panel", _voice_panel, "Plain attributes and size of the voice panel"),
    ("voice.gpu", _voice_gpu, "GPU preference, state, call and bridge"),
    ("pager", _pager, "Pager panel and the folders it watches"),
    ("pager.org", _pager_org, "Pager organisation block"),
)


_boot_lock = threading.Lock()


def _ensure_builtins() -> None:
    """Register the built-in parts once. The control plane answers on several threads, so a second caller waits
    for the first to finish instead of seeing half a list."""
    global _builtins_done
    if _builtins_done:
        return
    with _boot_lock:
        if _builtins_done:
            return
        with _lock:
            have = set(_providers) | set(_dynamic)
        for name, fn, about in _BUILTINS:
            if name not in have:  # a feature that registered first keeps its own
                register(name, fn, about)
        if "controls.block" not in have:
            register_dynamic("controls.block", _block_tails, _block_one, "One loop block by index")
        _builtins_done = True


# -- routes that need no Tk: they answer while the window is hung -----------------------------------------------


def pulse(app: Any, timeout: float = 3.0) -> dict[str, Any]:
    """Does the window's own thread answer? Sends it one empty job and times it."""
    from hive_planner.launcher.agent_control import _marshal

    began = time.perf_counter()
    answer = _marshal(app, lambda: {"ok": True}, max(0.2, min(float(timeout), 30.0)))
    return {"ok": True, "ui_responsive": answer.get("ok") is True, "latency_ms": round((time.perf_counter() - began) * 1000),
            "error": answer.get("error"), "pid": os.getpid(), "uptime_s": round(time.time() - _STARTED)}


def emergency(app: Any, args: dict[str, Any]) -> dict[str, Any]:
    """One look at everything that does not need the window: the pulse, every thread's stack, the recorded
    callback errors and dialogs, the controls tried through MCP, the control mode. Then, if the window answers, a
    cheap summary of the panels. Never waits more than the pulse timeout."""
    from hive_planner.launcher import ui_ctl, ui_probe

    out: dict[str, Any] = {"ok": True, "pulse": pulse(app, float(args.get("timeout") or 3.0))}
    out["threads"] = thread_dump(depth=int(args.get("depth") or 8))
    out["errors"] = ui_probe.errors({})["errors"][-10:]
    out["dialogs"] = ui_probe.dialogs({})["dialogs"][-10:]
    out["control"] = {"mode": ui_ctl.mode(), "recent": ui_ctl.log_rows(10)}
    if out["pulse"]["ui_responsive"]:
        from hive_planner.launcher.agent_control import _marshal

        def summary() -> dict[str, Any]:
            return {n: _call(app, n) for n in ("app", "controls", "app.background", "app.resize", "project", "loops")}

        out["panels"] = _marshal(app, summary, 8.0)
    else:
        out["hint"] = ("The window is not answering. The threads show where the main thread is. Controls with needs_ui "
                       "false (ctl.list) still work; loop.agnostic.stop stops the step list from here.")
    return out
