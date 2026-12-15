"""Live diagnostics for the launcher window, reached through the agent control plane (`ui.*` actions).

Everything here runs on the Tk thread (the caller marshals it). It can look at the widget tree, press a button,
set a field, and it records the dialogs the launcher shows and the exceptions a Tk callback raises, which a windowed
build otherwise throws away. Nothing here reaches outside the launcher's own window.
"""

from __future__ import annotations

import threading
import time
import tkinter as tk
from collections import deque
from tkinter import messagebox, ttk
from typing import Any

MAX_TEXT = 600
MAX_NODES = 1500
_LOG_LIMIT = 100
_lock = threading.Lock()
_dialogs: deque[dict[str, Any]] = deque(maxlen=_LOG_LIMIT)
_errors: deque[dict[str, Any]] = deque(maxlen=_LOG_LIMIT)
_policy = {"mode": "off"}  # off: dialogs show as usual. auto: they are recorded and answered at once
_installed = False

# what an automatic answer is for each dialog; a person never sees one in `auto`
_YES = {"askyesno": True, "askokcancel": True, "askretrycancel": True, "askyesnocancel": True,
        "askquestion": "yes", "showinfo": "ok", "showwarning": "ok", "showerror": "ok"}
_NO = {"askyesno": False, "askokcancel": False, "askretrycancel": False, "askyesnocancel": False,
       "askquestion": "no", "showinfo": "ok", "showwarning": "ok", "showerror": "ok"}


def _clip(value: object) -> str:
    text = str(value)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "…"


def _record(log: deque, row: dict[str, Any]) -> None:
    with _lock:
        row["n"] = (log[-1]["n"] + 1) if log else 1
        row["at"] = time.strftime("%H:%M:%S")
        log.append(row)


def install(root: tk.Misc) -> None:
    """Record every dialog and every Tk callback error from now on. Safe to call twice."""
    global _installed
    if _installed:
        return
    _installed = True
    for name in _YES:
        original = getattr(messagebox, name)

        def wrapped(title=None, message=None, *args, _name=name, _original=original, **kwargs):
            row = {"kind": _name, "title": _clip(title), "message": _clip(message)}
            if _policy["mode"] == "off":
                _record(_dialogs, row)
                return _original(title, message, *args, **kwargs)
            answer = (_YES if _policy["mode"] == "auto_yes" else _NO)[_name]
            row["answered"] = answer
            _record(_dialogs, row)
            return answer

        setattr(messagebox, name, wrapped)
    previous = root.report_callback_exception

    def report(exc, val, tb) -> None:
        import traceback

        _record(_errors, {"error": _clip(f"{exc.__name__}: {val}"),
                          "trace": _clip("".join(traceback.format_tb(tb)[-4:]))})
        previous(exc, val, tb)

    root.report_callback_exception = report


def _text_of(widget: tk.Misc) -> str | None:
    try:
        return _clip(widget.cget("text")) or None
    except tk.TclError:
        return None


def _value_of(widget: tk.Misc) -> str | None:
    try:
        if isinstance(widget, tk.Text):
            return _clip(widget.get("1.0", "end-1c"))
        if isinstance(widget, (tk.Entry, ttk.Entry, tk.Spinbox, ttk.Combobox)):
            return _clip(widget.get())
        var = widget.cget("textvariable")
        if var:
            return _clip(widget.getvar(str(var)))
        if isinstance(widget, (tk.Checkbutton, ttk.Checkbutton)):
            return _clip(widget.getvar(str(widget.cget("variable"))))
    except tk.TclError:
        pass
    return None


def _state_of(widget: tk.Misc) -> str | None:
    try:
        if isinstance(widget, ttk.Widget):
            return "disabled" if widget.instate(["disabled"]) else "normal"
        return str(widget.cget("state"))
    except (tk.TclError, AttributeError):
        return None


def _node(widget: tk.Misc) -> dict[str, Any]:
    row: dict[str, Any] = {"path": str(widget), "class": widget.winfo_class()}
    for key, value in (("text", _text_of(widget)), ("value", _value_of(widget)), ("state", _state_of(widget))):
        if value is not None:
            row[key] = value
    try:
        row["shown"] = bool(widget.winfo_viewable())
        row["box"] = [widget.winfo_rootx(), widget.winfo_rooty(), widget.winfo_width(), widget.winfo_height()]
    except tk.TclError:
        pass
    return row


def _walk(widget: tk.Misc):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def _matches(widget: tk.Misc, text: str | None, path: str | None, kind: str | None) -> bool:
    if path and str(widget) != path:
        return False
    if kind and widget.winfo_class().lower() != kind.lower():
        return False
    if text:
        want = text.lower()
        have = (_text_of(widget) or "").lower()
        return have == want or (want in have and len(have) < 80)
    return bool(path or kind)


def find(root: tk.Misc, args: dict[str, Any]) -> list[tk.Misc]:
    text, path, kind = args.get("text"), args.get("path"), args.get("kind")
    shown_only = args.get("shown", True)
    out = []
    start = root.nametowidget(str(args["under"])) if args.get("under") else root
    for widget in _walk(start):
        if not _matches(widget, str(text) if text else None, str(path) if path else None,
                        str(kind) if kind else None):
            continue
        try:
            if shown_only and not widget.winfo_viewable():
                continue
        except tk.TclError:
            continue
        out.append(widget)
    return out


def regions(app: Any) -> dict[str, tk.Misc]:
    """Named parts of the window: each dashboard tab (home, controls, projects, settings), the voice panel, and the
    whole window. A tab Hive adds later appears under its own lowercase name."""
    found: dict[str, tk.Misc] = {"window": app.root}
    notebook = getattr(app, "notebook", None)
    try:
        for tab in notebook.tabs() if notebook is not None else ():
            found[str(notebook.tab(tab, "text")).strip().lower()] = notebook.nametowidget(tab)
    except tk.TclError:
        pass
    for name, attr in (("voice", "voice_panel"), ("header", "container")):
        widget = getattr(app, attr, None)
        if widget is not None and name not in found:
            found[name] = widget
    return found


def _region_args(app: Any, args: dict[str, Any]) -> dict[str, Any]:
    """`region` (a name from `ui.regions`) stands for that part's path in `under`."""
    name = args.get("region")
    if not name:
        return args
    parts = regions(app)
    if str(name).lower() not in parts:
        raise KeyError(f"no region {name!r}: one of {', '.join(sorted(parts))}")
    return {**args, "under": str(parts[str(name).lower()])}


def list_regions(app: Any) -> dict[str, Any]:
    notebook = getattr(app, "notebook", None)
    chosen = None
    try:
        chosen = str(notebook.tab(notebook.select(), "text")) if notebook is not None else None
    except tk.TclError:
        pass
    rows = {name: _node(widget) for name, widget in regions(app).items()}
    return {"ok": True, "selected_tab": chosen, "regions": rows}


def select_tab(app: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Open a dashboard tab by its name, as a click on it does."""
    notebook, want = getattr(app, "notebook", None), str(args.get("name") or args.get("text") or "").strip().lower()
    if notebook is None or not want:
        return {"ok": False, "error": "name is required"}
    names = []
    for index, tab in enumerate(notebook.tabs()):
        name = str(notebook.tab(tab, "text"))
        names.append(name)
        if name.strip().lower() == want:
            notebook.select(tab)
            app._dashboard_tab = index
            notebook.update_idletasks()
            return {"ok": True, "selected_tab": name}
    return {"ok": False, "error": "no_such_tab", "tabs": names}


def scroll_to(root: tk.Misc, args: dict[str, Any]) -> dict[str, Any]:
    """Bring a widget into view in the scrolled page that holds it."""
    widget, problem = _one(root, args)
    if problem:
        return problem
    parent = widget.master
    while parent is not None and not isinstance(parent, tk.Canvas):
        parent = parent.master
    if parent is None:
        return {"ok": True, "scrolled": False, "widget": _node(widget)}
    root.update_idletasks()
    inner = parent.nametowidget(parent.winfo_children()[0]) if parent.winfo_children() else None
    height = max(1, (inner.winfo_height() if inner is not None else parent.winfo_height()))
    top = widget.winfo_rooty() - (inner.winfo_rooty() if inner is not None else 0)
    parent.yview_moveto(max(0.0, min(1.0, top / height)))
    return {"ok": True, "scrolled": True, "widget": _node(widget)}


_STATE_KEYS = ("listening", "muted", "running", "document", "status", "selected", "root")


def state(app: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Plain attributes (text, numbers, flags) of the app, the voice panel and controller, or of a named part
    (`part`: a dotted path from the app such as `_pager_panel.org`). Read-only; nothing is called."""
    target: Any = app
    for step in filter(None, str(args.get("part") or "").split(".")):
        if step.startswith("__"):
            return {"ok": False, "error": "private_part"}
        target = getattr(target, step, None)
        if target is None:
            return {"ok": False, "error": "no_such_part", "part": args.get("part")}
    out: dict[str, Any] = {}
    for key in dir(target):
        if key.startswith("__"):
            continue
        try:
            value = getattr(target, key)
        except Exception:  # noqa: BLE001 - a property that raises is not worth reporting
            continue
        if isinstance(value, (tk.StringVar, tk.IntVar, tk.BooleanVar, tk.DoubleVar)):
            try:
                value = value.get()
            except tk.TclError:
                continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[key] = _clip(value) if isinstance(value, str) else value
    return {"ok": True, "part": args.get("part") or "app", "attributes": out}


def tree(root: tk.Misc, args: dict[str, Any]) -> dict[str, Any]:
    """The widgets of the window. `under` limits it to one widget's path (`region` to a named part, see
    `ui.regions`); `shown` (default true) hides what is not on screen; `kinds` (a list of widget classes) keeps
    only those."""
    start = root
    if args.get("under"):
        start = root.nametowidget(str(args["under"]))
    kinds = {str(k).lower() for k in args.get("kinds") or []}
    shown_only = args.get("shown", True)
    rows, cut = [], False
    for widget in _walk(start):
        try:
            if shown_only and not widget.winfo_viewable():
                continue
        except tk.TclError:
            continue
        if kinds and widget.winfo_class().lower() not in kinds:
            continue
        if len(rows) >= MAX_NODES:
            cut = True
            break
        rows.append(_node(widget))
    return {"ok": True, "count": len(rows), "truncated": cut, "widgets": rows}


def read(root: tk.Misc, args: dict[str, Any]) -> dict[str, Any]:
    found = find(root, args)
    return {"ok": True, "count": len(found), "widgets": [_node(w) for w in found[:50]]}


def _one(root: tk.Misc, args: dict[str, Any]) -> tuple[tk.Misc | None, dict[str, Any] | None]:
    found = find(root, args)
    if not found:
        return None, {"ok": False, "error": "no_such_widget", "want": {k: args.get(k) for k in ("text", "path", "kind")}}
    if len(found) > 1 and args.get("index") is None:
        return None, {"ok": False, "error": "ambiguous_widget", "matches": [_node(w) for w in found[:10]],
                      "hint": "pass path, or index"}
    return found[int(args.get("index") or 0)], None


def click(root: tk.Misc, args: dict[str, Any]) -> dict[str, Any]:
    """Press a button the way a click does: its own command, only if it is enabled."""
    widget, problem = _one(root, args)
    if problem:
        return problem
    if _state_of(widget) == "disabled":
        return {"ok": False, "error": "widget_disabled", "widget": _node(widget)}
    invoke = getattr(widget, "invoke", None)
    if not callable(invoke):
        return {"ok": False, "error": "not_pressable", "widget": _node(widget)}
    before = (len(_dialogs), len(_errors))
    invoke()
    return {"ok": True, "pressed": _node(widget), "new_dialogs": len(_dialogs) - before[0],
            "new_errors": len(_errors) - before[1]}


def set_value(root: tk.Misc, args: dict[str, Any]) -> dict[str, Any]:
    widget, problem = _one(root, args)
    if problem:
        return problem
    value = str(args.get("value", ""))
    try:
        if isinstance(widget, tk.Text):
            widget.delete("1.0", "end")
            widget.insert("1.0", value)
        elif isinstance(widget, (tk.Checkbutton, ttk.Checkbutton)):
            widget.getvar(str(widget.cget("variable")))
            widget.setvar(str(widget.cget("variable")), 1 if value.lower() in ("1", "true", "yes", "on") else 0)
        elif isinstance(widget, ttk.Combobox):
            widget.set(value)
            widget.event_generate("<<ComboboxSelected>>")
        elif isinstance(widget, (tk.Entry, ttk.Entry, tk.Spinbox)):
            widget.delete(0, "end")
            widget.insert(0, value)
        else:
            return {"ok": False, "error": "not_settable", "widget": _node(widget)}
    except tk.TclError as exc:
        return {"ok": False, "error": f"set_failed: {exc}"}
    return {"ok": True, "widget": _node(widget)}


def dialogs(args: dict[str, Any]) -> dict[str, Any]:
    """The dialogs shown so far. `policy` (off, auto_yes, auto_no) decides whether the next ones are answered
    here without being shown; `clear` empties the record."""
    mode = args.get("policy")
    if mode is not None:
        if mode not in ("off", "auto_yes", "auto_no"):
            return {"ok": False, "error": "policy must be off, auto_yes or auto_no"}
        _policy["mode"] = mode
    if args.get("clear"):
        with _lock:
            _dialogs.clear()
    with _lock:
        return {"ok": True, "policy": _policy["mode"], "dialogs": list(_dialogs)}


def errors(args: dict[str, Any]) -> dict[str, Any]:
    """The exceptions a Tk callback raised since the launcher started."""
    if args.get("clear"):
        with _lock:
            _errors.clear()
    with _lock:
        return {"ok": True, "errors": list(_errors)}


def run(app: Any, action: str, args: dict[str, Any]) -> dict[str, Any]:
    root = app.root
    install(root)
    try:
        if action == "ui.regions":
            return list_regions(app)
        if action == "ui.tab":
            return select_tab(app, args)
        if action == "ui.state":
            return state(app, args)
        if action == "ui.diag":
            from hive_planner.launcher import ui_diag

            return ui_diag.run(app, args)
        args = _region_args(app, args)
        if action == "ui.tree":
            return tree(root, args)
        if action == "ui.read":
            return read(root, args)
        if action == "ui.click":
            return click(root, args)
        if action == "ui.set":
            return set_value(root, args)
        if action == "ui.scroll":
            return scroll_to(root, args)
        if action == "ui.dialogs":
            return dialogs(args)
        if action == "ui.errors":
            return errors(args)
    except KeyError as exc:
        return {"ok": False, "error": str(exc.args[0])}
    except tk.TclError as exc:
        return {"ok": False, "error": f"tk_error: {exc}"}
    return {"ok": False, "error": "agent_action_unknown", "action": action}
