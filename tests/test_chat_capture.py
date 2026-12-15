"""Hive Chat Capture receiver: pairing, auth, save, and extension install pairing."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from hive_planner import browser_ext, chat_capture
from hive_planner.chat_capture import CaptureError, CaptureServer, save_capture, validate_capture
from hive_planner.config import RepoPaths


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    (tmp_path / "local").mkdir()
    monkeypatch.setattr(chat_capture, "DEFAULT_PORT", 0)  # pairing is rewritten below with a free port
    return tmp_path


@pytest.fixture
def server(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    cfg = chat_capture.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg.write_text(json.dumps({"port": port, "token": "tok"}), encoding="utf-8")
    srv = CaptureServer(lambda: project, run_ingest=False).start()
    yield srv, project
    srv.stop()


def _post(port, body, token="tok", host=None, origin="chrome-extension://abc"):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/capture", data=json.dumps(body).encode(), method="POST"
    )
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if host:
        req.add_header("Host", host)
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


GOOD = {"site": "claude", "title": "My chat", "url": "https://claude.ai/chat/1", "markdown": "# My chat\n\nhi\n"}


def test_pairing_is_created_once_and_kept():
    first = chat_capture.load_pairing()
    assert chat_capture.load_pairing() == first
    assert len(first["token"]) >= 32


def test_capture_is_saved_under_chats_folder(server):
    srv, project = server
    status, body = _post(srv.port, GOOD)
    assert status == 200
    saved = project / body["saved"]
    assert saved.read_text(encoding="utf-8") == GOOD["markdown"]
    assert body["saved"].startswith("context-library/sources/chats/claude/")


def test_same_url_replaces_even_when_title_changes(server):
    srv, project = server
    _post(srv.port, GOOD)
    _post(srv.port, {**GOOD, "title": "Renamed", "markdown": "# Renamed\n\nmore\n"})
    files = list((project / "context-library/sources/chats/claude").glob("*.md"))
    assert len(files) == 1 and "Renamed" in files[0].read_text(encoding="utf-8")


def test_bad_token_is_refused(server):
    srv, project = server
    assert _post(srv.port, GOOD, token="nope")[0] == 401
    assert _post(srv.port, GOOD, token=None)[0] == 401
    assert not (project / "context-library").exists()


def test_web_page_origin_is_refused(server):
    srv, _ = server
    assert _post(srv.port, GOOD, origin="https://evil.example")[0] == 403


def test_foreign_host_header_is_refused(server):
    srv, _ = server
    assert _post(srv.port, GOOD, host="evil.example")[0] == 403


def test_no_active_project_gives_503(tmp_path):
    cfg = chat_capture.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"port": 0, "token": "tok"}), encoding="utf-8")
    srv = CaptureServer(lambda: None, run_ingest=False)
    port = srv._httpd.server_address[1]
    srv._httpd.RequestHandlerClass = chat_capture.make_handler(
        "tok", port, lambda: None, run_ingest=False, lock=__import__("threading").Lock()
    )
    srv.start()
    try:
        assert _post(port, GOOD)[0] == 503
    finally:
        srv.stop()


def test_validation_and_path_safety(tmp_path):
    with pytest.raises(CaptureError):
        validate_capture({"markdown": "  "})
    with pytest.raises(CaptureError):
        validate_capture([])
    result = save_capture(
        RepoPaths(root=tmp_path),
        {**GOOD, "site": "../../etc", "title": "..\\..\\x"},
        run_ingest=False,
    )
    assert (tmp_path / result["saved"]).resolve().is_relative_to((tmp_path / "context-library/sources/chats").resolve())


def test_install_pairs_the_copy_but_bundle_has_no_token(tmp_path):
    bundle = browser_ext.bundled_extension_dir()
    assert not (bundle / "hive-config.json").exists()
    dest = browser_ext.install_extension(tmp_path / "ext")
    cfg = json.loads((dest / "hive-config.json").read_text(encoding="utf-8"))
    assert cfg == chat_capture.load_pairing()


def _options(port, origin):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/capture", method="OPTIONS")
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers.get("Access-Control-Allow-Origin")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Access-Control-Allow-Origin")


def test_preflight_only_for_extension_origins(server):
    srv, _ = server
    assert _options(srv.port, "chrome-extension://abc") == (204, "chrome-extension://abc")
    assert _options(srv.port, "https://evil.example") == (403, None)
    assert _options(srv.port, None)[0] == 403


def test_private_network_preflight_is_answered_for_extensions_only(server):
    srv, _ = server
    for origin, expect in (("chrome-extension://abc", "true"), ("https://evil.example", None)):
        req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/capture", method="OPTIONS")
        req.add_header("Origin", origin)
        req.add_header("Access-Control-Request-Private-Network", "true")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                got = (resp.status, resp.headers.get("Access-Control-Allow-Private-Network"), resp.headers.get("Vary"))
        except urllib.error.HTTPError as exc:
            got = (exc.code, exc.headers.get("Access-Control-Allow-Private-Network"), None)
        if expect:
            assert got == (204, "true", "Origin")
        else:
            assert got[0] == 403 and got[1] is None


def test_stopping_a_listener_that_never_started_does_not_hang(tmp_path):
    cfg = chat_capture.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"port": 0, "token": "tok"}), encoding="utf-8")
    CaptureServer(lambda: tmp_path, run_ingest=False).stop()  # returns instead of blocking


def test_a_busy_port_returns_none_not_an_error(server):
    srv, project = server
    assert chat_capture.start_server(lambda: project, run_ingest=False) is None


def test_portable_build_bundles_the_extension():
    from pathlib import Path

    spec = (Path(__file__).resolve().parents[1] / "packaging" / "hive_planner_portable.spec").read_text(encoding="utf-8")
    assert '"browser_extension"' in spec and "hive_planner/browser_extension" in spec


def test_manifest_references_only_files_that_exist():
    bundle = browser_ext.bundled_extension_dir()
    manifest = browser_ext.read_manifest()
    names = [manifest["background"]["service_worker"], manifest["action"]["default_popup"], *manifest["icons"].values()]
    for script in manifest["content_scripts"]:
        names += script["js"] + script.get("css", [])
    missing = [n for n in names if not (bundle / n).is_file()]
    assert not missing


def test_manifest_scope_is_narrow():
    manifest = browser_ext.read_manifest()
    matches = manifest["content_scripts"][0]["matches"]
    assert "<all_urls>" not in matches and "https://*/*" not in matches
    assert "https://chatgpt.com/*" not in matches  # ChatGPT only on conversation pages
    assert "http://127.0.0.1/*" in manifest["host_permissions"]


def test_corrupt_pairing_is_kept_aside_and_replaced():
    cfg = chat_capture.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("{not json", encoding="utf-8")
    fresh = chat_capture.load_pairing()
    assert len(fresh["token"]) >= 32
    assert cfg.with_name(cfg.name + ".bad").read_text(encoding="utf-8") == "{not json"
    assert chat_capture.load_pairing() == fresh  # and it stays put


def test_simultaneous_first_starts_agree_on_one_token():
    import threading

    got: list[str] = []
    gate = threading.Barrier(8)

    def worker():
        gate.wait()
        got.append(chat_capture.load_pairing()["token"])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(got) == 8 and len(set(got)) == 1
    assert not list(chat_capture.config_path().parent.glob("*.tmp"))  # no leftovers


def test_separate_processes_starting_together_agree_on_one_token(tmp_path):
    import subprocess
    import sys
    import time

    code = (
        "import sys,time\n"
        "while time.time() < float(sys.argv[1]): pass\n"
        "from hive_planner.chat_capture import load_pairing\n"
        "print(load_pairing()['token'])\n"
    )
    env = dict(__import__("os").environ, LOCALAPPDATA=str(tmp_path / "xproc"))
    go = time.time() + 3
    procs = [subprocess.Popen([sys.executable, "-c", code, str(go)], env=env, stdout=subprocess.PIPE, text=True) for _ in range(4)]
    tokens = [p.communicate(timeout=60)[0].strip() for p in procs]
    assert len(tokens) == 4 and len(set(tokens)) == 1 and tokens[0]


def test_cli_serve_reports_a_busy_port_and_exits_1(server, capsys):
    from hive_planner.cli import main

    srv, project = server
    assert main(["--root", str(project), "chat-capture", "serve"]) == 1
    assert "could not listen" in capsys.readouterr().err


def test_cli_serve_receives_a_capture_then_stops(tmp_path, monkeypatch):
    import socket
    import threading

    from hive_planner.cli import main

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = chat_capture.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"port": port, "token": "tok"}), encoding="utf-8")
    project = tmp_path / "proj"
    project.mkdir()

    # serve_forever blocks until Ctrl+C; stand in for it so the test can send one capture and "press" it
    real = chat_capture.CaptureServer.serve_forever
    done = threading.Event()

    def serve_then_interrupt(self):
        t = threading.Thread(target=real, args=(self,), daemon=True)
        t.start()
        status, body = _post(port, GOOD)
        done.status, done.body = status, body
        raise KeyboardInterrupt

    monkeypatch.setattr(chat_capture.CaptureServer, "serve_forever", serve_then_interrupt)
    assert main(["--root", str(project), "chat-capture", "serve", "--no-ingest"]) == 0
    assert done.status == 200 and (project / done.body["saved"]).is_file()
    # the listener was released on the way out
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))


def _raw(port, data, wait=0.4):
    import socket
    import time

    with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
        c.sendall(data)
        time.sleep(wait)
        try:
            reply = c.recv(4096).decode("latin-1")
        except OSError:
            reply = ""
    return reply.split("\r\n")[0]


def test_hostile_requests_get_clean_answers_and_leave_the_listener_up(server, capsys):
    srv, project = server
    head = f"Host: 127.0.0.1:{srv.port}\r\nAuthorization: Bearer tok\r\nOrigin: chrome-extension://x\r\n"
    cases = {
        "POST /capture HTTP/1.1\r\n" + head + "\r\n": "411",  # no length
        "POST /capture HTTP/1.1\r\n" + head + "Content-Length: -5\r\n\r\n": "413",
        "POST /capture HTTP/1.1\r\n" + head + f"Content-Length: {chat_capture.MAX_BODY_BYTES + 1}\r\n\r\n": "413",
        "POST /capture HTTP/1.1\r\n" + head + "Transfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n": "411",
        "POST /capture HTTP/1.1\r\n" + head + "Content-Length: 5\r\n\r\nhello": "400",
        "POST /capture HTTP/1.1\r\n" + head + "Content-Length: 2\r\n\r\n[]": "400",
        "PUT /capture HTTP/1.1\r\n" + head + "Content-Length: 2\r\n\r\n{}": "501",
        "POST /capture/../x HTTP/1.1\r\n" + head + "Content-Length: 2\r\n\r\n{}": "404",
    }
    for request, status in cases.items():
        assert _raw(srv.port, request.encode()).split(" ")[1] == status, request
    assert _post(srv.port, GOOD)[0] == 200  # still serving
    assert len(list((project / "context-library").rglob("*.md"))) == 1  # only the valid capture was saved
    assert "Traceback" not in capsys.readouterr().err  # a client that hangs up is not an error


def test_a_failing_ingest_keeps_the_saved_capture_and_says_so(tmp_path, monkeypatch):
    import hive_planner.pipeline as pipeline

    def boom(_paths, **_kw):
        raise RuntimeError("index busy")

    monkeypatch.setattr(pipeline, "ingest", boom)
    result = save_capture(RepoPaths(root=tmp_path), GOOD, run_ingest=True)
    assert (tmp_path / result["saved"]).read_text(encoding="utf-8") == GOOD["markdown"]  # nothing lost
    assert result["ingested"] is False
    assert "ingest failed: index busy" in result["warnings"][0]


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Café planning", "cafe-planning"),
        ("Zoë's naïve résumé", "zoe-s-naive-resume"),
        ("日本語のチャット", "chat"),  # no Latin letters: the title stays inside the file
        ("Пример чата", "chat"),
        ("a/b\\c:d*e?", "a-b-c-d-e"),
        ("   ", "chat"),
    ],
)
def test_file_names_are_ascii_and_keep_what_they_can(title, expected):
    assert chat_capture._slug(title, 60, "chat") == expected


def test_a_non_latin_title_still_gets_its_name_in_the_index(tmp_path):
    result = save_capture(
        RepoPaths(root=tmp_path),
        {"site": "claude", "title": "日本語のチャット", "url": "https://claude.ai/chat/9", "markdown": "# 日本語のチャット\n\nこんにちは\n"},
        run_ingest=True,
    )
    assert result["saved"].isascii() and result["ingested"]
    idx = json.loads((tmp_path / "context-library/indexes/document-index.json").read_text(encoding="utf-8"))
    assert idx["documents"][0]["title"] == "日本語のチャット"


def test_ping_answers_only_for_a_loopback_host(server):
    srv, _ = server
    with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/ping", timeout=5) as resp:
        assert json.loads(resp.read()) == {"ok": True, "app": "hive-planner"}
    assert _raw(srv.port, f"GET /ping HTTP/1.1\r\nHost: evil.example\r\n\r\n".encode()).split(" ")[1] == "404"
    assert _raw(srv.port, f"GET /nope HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\n\r\n".encode()).split(" ")[1] == "404"


def test_load_pairing_without_create_says_not_paired():
    with pytest.raises(CaptureError) as err:
        chat_capture.load_pairing(create=False)
    assert err.value.status == 404


def test_pairing_still_works_on_a_file_system_without_hard_links(monkeypatch):
    def no_links(*_a, **_k):
        raise OSError("hard links not supported")

    monkeypatch.setattr(chat_capture.os, "link", no_links)
    pairing = chat_capture.load_pairing()
    assert len(pairing["token"]) >= 32
    assert chat_capture.load_pairing() == pairing
    assert not list(chat_capture.config_path().parent.glob("*.tmp"))


def test_a_process_that_loses_the_creation_race_adopts_the_winners_token(monkeypatch):
    winner = {"port": 47615, "token": "winner-token"}
    real_link = chat_capture.os.link

    def someone_else_got_there_first(tmp, dest):
        chat_capture.Path(dest).write_text(json.dumps(winner), encoding="utf-8")
        return real_link(tmp, dest)  # now raises FileExistsError

    monkeypatch.setattr(chat_capture.os, "link", someone_else_got_there_first)
    assert chat_capture.load_pairing() == winner


def test_an_unexpected_error_is_answered_with_500_and_the_listener_survives(server, monkeypatch):
    srv, _ = server
    real = chat_capture.save_capture
    monkeypatch.setattr(chat_capture, "save_capture", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk exploded")))
    status, body = _post(srv.port, GOOD)
    assert status == 500 and "disk exploded" in body["error"]
    monkeypatch.setattr(chat_capture, "save_capture", real)
    assert _post(srv.port, GOOD)[0] == 200


def _adapter_hosts() -> set[str]:
    import re

    js = (browser_ext.bundled_extension_dir() / "content" / "adapters.js").read_text(encoding="utf-8")
    hosts = {h for block in re.findall(r"hosts:\s*\[([^\]]*)\]", js) for h in re.findall(r'"([^"]+)"', block)}
    generic = re.search(r"GENERIC_HOSTS = \{(.*?)\n  \};", js, re.S).group(1)
    return hosts | set(re.findall(r'"([a-z0-9.\-]+)":\s*"', generic))


def test_every_site_the_reader_knows_is_injected_and_permitted():
    import re

    manifest = browser_ext.read_manifest()
    injected = {re.match(r"https://([^/]+)/", m).group(1) for m in manifest["content_scripts"][0]["matches"]}
    permitted = " ".join(manifest["host_permissions"])
    for host in _adapter_hosts():
        assert host in injected, f"{host} has an adapter but the manifest does not inject on it"
    for host in injected:
        assert host in permitted, f"{host} is injected but missing from host_permissions"
        bare = host.removeprefix("www.")
        assert bare in _adapter_hosts(), f"{host} is injected but adapters.js does not know it"


# --- choosing a project -------------------------------------------------------


@pytest.fixture
def two_projects(tmp_path):
    import socket

    roots = {name: tmp_path / name for name in ("alpha", "beta")}
    for root in roots.values():
        root.mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = chat_capture.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"port": port, "token": "tok"}), encoding="utf-8")
    listed = [{"id": f"link-{n}", "name": n, "active": n == "alpha", "root": r} for n, r in roots.items()]
    srv = CaptureServer(lambda: roots["alpha"], run_ingest=False, projects=lambda: listed).start()
    yield srv, roots
    srv.stop()


def _get_projects(port, token="tok", origin=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/projects")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_the_project_list_names_linked_projects_without_their_folders(two_projects):
    srv, _ = two_projects
    status, body = _get_projects(srv.port)
    assert status == 200
    assert body["projects"] == [
        {"id": "link-alpha", "name": "alpha", "active": True},
        {"id": "link-beta", "name": "beta", "active": False},
    ]
    assert _get_projects(srv.port, token="nope")[0] == 401
    assert _get_projects(srv.port, token=None)[0] == 401
    assert _get_projects(srv.port, origin="https://evil.example")[0] == 403


def test_a_capture_goes_to_the_chosen_project(two_projects):
    srv, roots = two_projects
    status, body = _post(srv.port, {**GOOD, "project": "link-beta"})
    assert status == 200 and body["project"] == "beta"
    assert (roots["beta"] / body["saved"]).is_file()
    assert not (roots["alpha"] / "context-library").exists()


def test_without_a_choice_the_active_project_is_used(two_projects):
    srv, roots = two_projects
    body = _post(srv.port, GOOD)[1]
    assert body["project"] == "alpha" and (roots["alpha"] / body["saved"]).is_file()


def test_a_folder_that_is_not_linked_is_refused(two_projects, tmp_path):
    srv, _ = two_projects
    for wanted in (str(tmp_path / "elsewhere"), "link-gone", "..", 7):
        status, body = _post(srv.port, {**GOOD, "project": wanted})
        assert status == 409 and "no longer linked" in body["error"], wanted
    assert not list(tmp_path.glob("**/context-library"))


def test_launcher_lists_existing_workspaces_and_tells_same_names_apart(tmp_path):
    from hive_planner.launcher.app import _capture_projects

    one, two, other = tmp_path / "a" / "game", tmp_path / "b" / "game", tmp_path / "tool"
    for folder in (one, two, other):
        folder.mkdir(parents=True)
    links = [str(one), str(two), str(other), str(tmp_path / "gone")]
    found = _capture_projects(str(two), links)
    assert [e["name"] for e in found] == ["game  (a)", "game  (b)", "tool"]
    assert [e["active"] for e in found] == [False, True, False]
    assert _capture_projects(str(other), [])[0]["name"] == "tool"  # the active one is offered even if not recent


def test_each_saved_capture_is_announced_and_a_failing_listener_does_not_lose_it(tmp_path):
    import socket

    project = tmp_path / "proj"
    project.mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = chat_capture.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"port": port, "token": "tok"}), encoding="utf-8")
    seen: list = []

    def listener(link, root, result):
        seen.append((link, root, result))
        raise RuntimeError("the window is gone")

    srv = CaptureServer(lambda: project, run_ingest=False, on_saved=listener).start()
    try:
        status, body = _post(srv.port, GOOD)
        assert _post(srv.port, GOOD, token="nope")[0] == 401
    finally:
        srv.stop()
    assert status == 200 and (project / body["saved"]).is_file()
    assert len(seen) == 1  # a refused request announces nothing
    link, root, result = seen[0]
    assert link == str(project) and root == project  # the project is named even when none was chosen
    assert result["title"] == "My chat" and result["saved"] == body["saved"]


def test_a_capture_with_no_choice_still_names_the_active_project(two_projects):
    srv, roots = two_projects
    seen: list = []
    handler = chat_capture.make_handler(
        "tok", srv.port, lambda: roots["beta"], run_ingest=False, lock=__import__("threading").Lock(),
        projects=lambda: [{"id": f"link-{n}", "name": n, "active": n == "beta", "root": r} for n, r in roots.items()],
        on_saved=lambda link, root, result: seen.append((link, root)),
    )
    srv._httpd.RequestHandlerClass = handler
    assert _post(srv.port, GOOD)[0] == 200
    assert seen == [("link-beta", roots["beta"])]
