"""Receiver for the Hive Chat Capture browser extension (spec browser-extension, section Hand-off).

The extension posts a captured web chat to a loopback-only HTTP listener. A capture is saved as
Markdown under ``context-library/sources/chats/<site>/`` of the active project and then ingested,
so it is part of the project's context with no download step.

Security: the listener binds 127.0.0.1 only. Every capture needs the per-install bearer token,
a loopback Host header (refuses DNS rebinding), and, when a browser sends an Origin, an extension
origin. Size is capped. Nothing is read from the request except the fields below.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import threading
import unicodedata
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from hive_planner.config import RepoPaths

DEFAULT_PORT = 47615
MAX_BODY_BYTES = 20 * 1024 * 1024
CONFIG_NAME = "chat-capture.json"
EXTENSION_CONFIG_NAME = "hive-config.json"
CHATS_DIR = "chats"
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
_EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://")


class CaptureError(Exception):
    """A capture was refused; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# --- pairing ----------------------------------------------------------------

def config_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "HivePlanner" / CONFIG_NAME


_PAIRING_LOCK = threading.Lock()


def _read_pairing(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("token") and isinstance(data.get("port"), int):
        return {"port": data["port"], "token": str(data["token"])}
    return None


def load_pairing(*, create: bool = True) -> dict:
    """Return ``{"port", "token"}``. The token is made once and then kept, so an installed
    extension keeps working across Hive restarts.

    Two Hive processes starting together must end up with one token, and a half-written file must
    never be seen, so the file is written aside and linked into place only if nobody beat us to it.
    """
    path = config_path()
    found = _read_pairing(path)
    if found:
        return found
    if not create:
        raise CaptureError("Not paired yet.", 404)
    with _PAIRING_LOCK:  # threads of this process take turns; other processes meet at os.link below
        found = _read_pairing(path)  # someone may have finished while we waited
        if found:
            return found
        return _create_pairing(path)


def _create_pairing(path: Path) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and _read_pairing(path) is None:  # malformed: keep it for inspection, never erase a good one
        try:
            path.replace(path.with_name(path.name + ".bad"))
        except OSError:
            pass
    data = {"port": DEFAULT_PORT, "token": secrets.token_urlsafe(32)}
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{secrets.token_hex(4)}.tmp")  # unique per writer, threads too
    tmp.write_text(json.dumps(data), encoding="utf-8")
    try:
        os.link(tmp, path)  # fails if another process created the file first
    except FileExistsError:
        data = _read_pairing(path) or data
    except OSError:  # a file system without hard links
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass  # a stray scratch file is harmless; failing here would lose a good pairing
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return data


def write_extension_config(extension_dir: Path) -> Path:
    """Write the port and token into an installed copy of the extension."""
    pairing = load_pairing()
    target = Path(extension_dir) / EXTENSION_CONFIG_NAME
    target.write_text(json.dumps(pairing, indent=2) + "\n", encoding="utf-8")
    return target


# --- saving -----------------------------------------------------------------

def _slug(text: str, limit: int, fallback: str) -> str:
    """ASCII-only, so printing the path never fails on a console with a legacy code page.

    Accents fold to their letter ("Café" -> "cafe"). A title with no Latin letters falls back to
    ``fallback``; its readable title still lives inside the file and in the index.
    """
    folded = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")[:limit].strip("-")
    return cleaned or fallback


def validate_capture(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise CaptureError("Body must be a JSON object.")
    markdown = payload.get("markdown")
    if not isinstance(markdown, str) or not markdown.strip():
        raise CaptureError("The capture has no markdown.")
    return {
        "site": _slug(payload.get("site") or "web-chat", 40, "web-chat"),
        "title": str(payload.get("title") or "chat")[:200],
        "url": str(payload.get("url") or "")[:2000],
        "markdown": markdown,
    }


def save_capture(paths: RepoPaths, payload: object, *, run_ingest: bool = True) -> dict:
    """Write one capture into the project and ingest it. The same chat (same URL) is updated in place."""
    capture = validate_capture(payload)
    folder = paths.sources / CHATS_DIR / capture["site"]
    key = hashlib.sha256((capture["url"] or capture["title"]).encode("utf-8")).hexdigest()[:10]
    dest = folder / f"{_slug(capture['title'], 60, 'chat')}-{key}.md"
    root = (paths.sources / CHATS_DIR).resolve()
    if root not in dest.resolve().parents:
        raise CaptureError("Refused an unsafe file name.")
    folder.mkdir(parents=True, exist_ok=True)
    # A re-capture of the same URL under a changed title would leave the old file behind.
    for old in folder.glob(f"*-{key}.md"):
        if old != dest:
            old.unlink(missing_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(capture["markdown"], encoding="utf-8", newline="\n")
    tmp.replace(dest)
    result = {"saved": dest.relative_to(paths.root).as_posix(), "ingested": False}
    if run_ingest:
        from hive_planner.pipeline import ingest

        try:
            report = ingest(paths)
            result["ingested"] = True
            result["warnings"] = list(report.warnings)[:5]
        except Exception as exc:  # the capture is saved either way; ingest can be re-run
            result["warnings"] = [f"Saved, but ingest failed: {exc}"]
    return result


# --- server -----------------------------------------------------------------

# Returns the linked projects as {"id", "name", "active", "root"}. ``id`` is what the extension
# sends back; ``root`` stays on this side.
ProjectList = Callable[[], list[dict]]
# Told (id of the project saved into, its folder, result) after each saved capture. The id is None only
# when that folder is not in the project list.
SavedListener = Callable[[str | None, Path, dict], None]


def make_handler(
    token: str,
    port: int,
    project_root: Callable[[], Path | None],
    *,
    run_ingest: bool,
    lock: threading.Lock,
    projects: ProjectList | None = None,
    on_saved: SavedListener | None = None,
):
    def linked() -> list[dict]:
        if projects is not None:
            return projects()
        root = project_root()
        return [] if root is None else [{"id": str(root), "name": Path(root).name, "active": True, "root": root}]

    def chosen_root(payload: object) -> Path:
        """The project this capture goes to. Only a linked project can be named, never a free path."""
        wanted = payload.get("project") if isinstance(payload, dict) else None
        if not wanted:
            root = project_root()
            if root is None:
                raise CaptureError("Hive Planner has no active project.", 503)
            return Path(root)
        for entry in linked():
            if entry["id"] == wanted:
                return Path(entry["root"])
        raise CaptureError("That project is no longer linked in Hive Planner. Choose another.", 409)

    def link_of(payload: dict, root: Path) -> str | None:
        """Which project this was, fixed now: the active one may change before anyone is told."""
        if payload.get("project"):
            return payload["project"]
        same = [entry for entry in linked() if Path(entry["root"]) == root]
        same.sort(key=lambda entry: not entry["active"])
        return same[0]["id"] if same else None

    class Handler(BaseHTTPRequestHandler):
        server_version = "HiveChatCapture"
        timeout = 30  # a client that stalls mid-request must not hold a thread forever

        def log_message(self, *_args) -> None:  # keep the console quiet
            return

        def _reply(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            origin = self.headers.get("Origin") or ""
            if origin.startswith(_EXTENSION_ORIGINS):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            try:
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass  # the client hung up before the answer; there is nobody to tell

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in {f"{name}:{port}" for name in _LOOPBACK_HOSTS}

        def do_OPTIONS(self) -> None:
            # Extensions with host permission skip CORS; this covers a browser that preflights anyway.
            origin = self.headers.get("Origin") or ""
            if self._host_ok() and origin.startswith(_EXTENSION_ORIGINS):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "POST")
                # Chrome asks this when a request to a loopback address comes from another context.
                if self.headers.get("Access-Control-Request-Private-Network"):
                    self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Vary", "Origin")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._reply(403, {"error": "forbidden"})

        def _authorize(self) -> None:
            """Refuse anything but a paired extension talking to this computer."""
            if not self._host_ok():
                raise CaptureError("Bad Host header.", 403)
            origin = self.headers.get("Origin")
            if origin and not origin.startswith(_EXTENSION_ORIGINS):
                raise CaptureError("Not an extension origin.", 403)
            supplied = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(supplied.encode(), token.encode()):
                raise CaptureError("Bad token. Reinstall the extension from Hive Planner.", 401)

        def do_GET(self) -> None:
            if self.path == "/ping" and self._host_ok():
                self._reply(200, {"ok": True, "app": "hive-planner"})
                return
            try:
                if self.path != "/projects":
                    raise CaptureError("not found", 404)
                self._authorize()
                listed = [{key: entry[key] for key in ("id", "name", "active")} for entry in linked()]
                self._reply(200, {"projects": listed})
            except CaptureError as exc:
                self._reply(exc.status, {"error": str(exc)})
            except Exception as exc:  # never let one request kill the listener
                self._reply(500, {"error": f"Hive could not list the projects: {exc}"})

        def do_POST(self) -> None:
            try:
                if self.path != "/capture":
                    raise CaptureError("not found", 404)
                self._authorize()
                try:
                    length = int(self.headers.get("Content-Length") or "")
                except ValueError:
                    raise CaptureError("Content-Length is required.", 411) from None
                if length <= 0 or length > MAX_BODY_BYTES:
                    raise CaptureError("Body is empty or too large.", 413)
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise CaptureError("Body is not valid JSON.") from None
                root = chosen_root(payload)
                with lock:  # one ingest at a time
                    result = save_capture(RepoPaths(root=root), payload, run_ingest=run_ingest)
                result["project"] = root.name
                if on_saved is not None:
                    title = str(payload.get("title") or "chat")[:200]
                    try:
                        on_saved(link_of(payload, root), root, {**result, "title": title})
                    except Exception:  # noqa: BLE001 - the capture is saved; a notice must not fail it
                        pass
                self._reply(200, result)
            except CaptureError as exc:
                self._reply(exc.status, {"error": str(exc)})
            except Exception as exc:  # never let one request kill the listener
                self._reply(500, {"error": f"Hive could not save the capture: {exc}"})

    return Handler


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    """Refuses a port another process already holds.

    The standard server sets SO_REUSEADDR, which on Windows lets a second listener bind the same
    port, so two Hive windows would split the extension's requests between them.
    """

    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class CaptureServer:
    """The loopback listener, run on a background thread so the launcher can host it."""

    def __init__(
        self,
        project_root: Callable[[], Path | None],
        *,
        run_ingest: bool = True,
        projects: ProjectList | None = None,
        on_saved: SavedListener | None = None,
    ) -> None:
        self._pairing = load_pairing()
        self.port: int = self._pairing["port"]
        handler = make_handler(
            self._pairing["token"],
            self.port,
            project_root,
            run_ingest=run_ingest,
            lock=threading.Lock(),
            projects=projects,
            on_saved=on_saved,
        )
        self._httpd = _ExclusiveHTTPServer(("127.0.0.1", self.port), handler)
        self._serving = False
        self._thread = threading.Thread(target=self.serve_forever, name="hive-chat-capture", daemon=True)

    def start(self) -> CaptureServer:
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        self._serving = True
        self._httpd.serve_forever()

    def stop(self) -> None:
        # shutdown() waits for serve_forever to exit, so it would hang on a listener never started
        if self._thread.is_alive() or self._serving:
            self._httpd.shutdown()
        self._httpd.server_close()


def start_server(
    project_root: Callable[[], Path | None],
    *,
    run_ingest: bool = True,
    projects: ProjectList | None = None,
    on_saved: SavedListener | None = None,
) -> CaptureServer | None:
    """Start the listener, or return None when the port is taken (another Hive already serves it)."""
    try:
        return CaptureServer(project_root, run_ingest=run_ingest, projects=projects, on_saved=on_saved).start()
    except OSError:
        return None
