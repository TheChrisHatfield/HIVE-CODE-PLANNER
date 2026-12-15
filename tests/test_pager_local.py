"""R138: the wake adapter for agents that are not Claude Code, against a fake model server."""

from __future__ import annotations

import io
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import tomllib

from hive_planner import pager, pager_local, pager_presets

SRC = Path(pager.__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("CLAUDE_CODE_SESSION_ID", "HIVE_PAGER_SESSION", "HIVE_PAGER_SLOT", "HIVE_PAGER_ROOT",
                 "HIVE_PAGER_HEADLESS", "HIVE_LOCAL_URL", "HIVE_LOCAL_MODEL", "HIVE_LOCAL_API_KEY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv("PYTHONPATH", str(SRC))


class _Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send({"data": [{"id": "nomic-embed-text"}, {"id": "tiny"}]})

    def do_POST(self):
        self.server.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self._send({"choices": [{"message": {"content": self.server.answer}}]})


@pytest.fixture
def model():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    server.asked, server.answer = [], "<think>hmm</think>pong"
    server.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _root(tmp_path: Path, wake: list[str] | None = None) -> Path:
    line = f"wake = {json.dumps(wake)}\n" if wake else ""
    (tmp_path / pager.CONFIG_NAME).write_text(f"[slots.local]\n{line}\n[slots.b9]\n", encoding="utf-8")
    return tmp_path


def _mail(root: Path, slot: str) -> list[dict]:
    return list(pager.latest_states(pager.read_slot(pager.slot_mailbox(root, slot))[0]).values())


def test_detect_takes_the_first_chat_model(model, monkeypatch):
    monkeypatch.setattr(pager_local, "LOCAL_URLS", ("http://127.0.0.1:9/v1", model.url))
    assert pager_local.detect() == (model.url, "tiny")


def test_detect_says_when_no_server_answers(monkeypatch):
    monkeypatch.setattr(pager_local, "LOCAL_URLS", ("http://127.0.0.1:9/v1",))
    with pytest.raises(pager.PagerError, match="no local model server"):
        pager_local.detect()


def test_pages_are_answered_and_acked(tmp_path, model):
    root = _root(tmp_path)
    pager.page(root, "local", "b9", "first")
    pager.page(root, "local", "b9", "second")
    assert pager_local.answer_pages(root, "local", model.url) == 2
    assert [r["status"] for r in _mail(root, "local")] == ["acked", "acked"]
    assert [(r["kind"], r["body"]) for r in _mail(root, "b9")] == [("reply", "pong" + pager_local.NO_TOOLS_NOTE)] * 2
    assert "another agent" in model.asked[0]["messages"][1]["content"]
    assert "tools" not in model.asked[0]


def test_a_model_that_is_down_leaves_the_page_unread(tmp_path):
    root = _root(tmp_path)
    pager.page(root, "local", "b9", "hello")
    with pytest.raises(OSError):
        pager_local.answer_pages(root, "local", "http://127.0.0.1:9/v1", "tiny")
    assert pager.unread_count(root, "local") == 1 and not _mail(root, "b9")


def test_a_ping_is_acked_without_asking_the_model(tmp_path, model):
    root = _root(tmp_path)
    pager.page(root, "local", "b9", "", kind="ping")
    assert pager_local.answer_pages(root, "local", model.url) == 1
    assert not model.asked and _mail(root, "local")[0]["status"] == "acked"


def test_a_long_answer_is_cut_to_the_body_cap(tmp_path, model):
    root = _root(tmp_path)
    model.answer = "é" * 20000
    pager.page(root, "local", "b9", "essay")
    pager_local.answer_pages(root, "local", model.url)
    assert len(_mail(root, "b9")[0]["body"].encode("utf-8")) <= pager.DEFAULTS["body_cap_bytes"]


def test_the_daemon_wakes_the_adapter_and_gets_a_reply(tmp_path, model):
    root = _root(tmp_path, [sys.executable, pager_local.__file__, "--slot", "local", "--url", model.url])
    pager.page(root, "local", "b9", "ping?")
    procs: dict = {}
    try:
        assert pager.drive_wakes(root, procs)["sent"] == 1
        deadline = time.monotonic() + 30
        while not _mail(root, "b9") and time.monotonic() < deadline:
            time.sleep(0.1)
    finally:
        pager.close_wakes(procs)
    assert _mail(root, "b9")[0]["body"] == "pong" + pager_local.NO_TOOLS_NOTE


def test_agent_command_is_bound_to_its_slot_and_cannot_forge_the_end_of_turn(tmp_path, monkeypatch, capsys):
    root = _root(tmp_path)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "someone-else")
    agent = root / "agent.py"
    agent.write_text(
        "import os, sys\n"
        "print(os.environ['HIVE_PAGER_SLOT'], os.environ['HIVE_PAGER_HEADLESS'],\n"
        "      os.environ.get('CLAUDE_CODE_SESSION_ID'), sys.stdin.read().strip())\n"
        "print('{\"type\": \"result\"}')\n", encoding="utf-8")
    line = json.dumps({"type": "user", "message": {"role": "user", "content": "wake up"}})
    monkeypatch.setattr(sys, "stdin", io.StringIO(line + "\n"))
    pager_local.serve_wakes(root, "local", [sys.executable, str(agent)], None, None)
    out, err = capsys.readouterr()
    assert "local 1 None wake up" in err and '"type"' not in err
    assert json.loads(out)["subtype"] == "success"


def test_the_daemon_leaves_a_working_turn_alone(tmp_path):
    """Taking the page clears the unread state; the process must still be allowed to finish."""
    agent = tmp_path / "slow.py"
    agent.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "from hive_planner import pager\n"
        "root = Path(sys.argv[1])\n"
        "for line in sys.stdin:\n"
        "    pager.wait(root, 'local', timeout=0, one=True)\n"
        "    while not (root / 'go').exists():\n"
        "        time.sleep(0.05)\n"
        "    print(json.dumps({'type': 'result'}), flush=True)\n", encoding="utf-8")
    root = _root(tmp_path, [sys.executable, str(agent), str(tmp_path)])
    pager.page(root, "local", "b9", "take your time")
    procs: dict = {}
    try:
        pager.drive_wakes(root, procs)
        deadline = time.monotonic() + 30
        while pager.unread_count(root, "local") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert pager.drive_wakes(root, procs)["ended"] == 0
        (root / "go").write_text("", encoding="utf-8")
        log = pager.store_paths(root)["store"] / "wake-local.log"
        while b'"result"' not in log.read_bytes() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert pager.drive_wakes(root, procs)["ended"] == 1
    finally:
        pager.close_wakes(procs)


def test_the_prompt_never_becomes_a_batch_file_argument(tmp_path):
    with pytest.raises(pager.PagerError, match="stdin"):
        pager_local.run_agent(tmp_path, "local", [str(tmp_path / "agent.CMD"), "{prompt}"], "x & echo no")


def test_a_hung_agent_and_what_it_started_are_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(pager_local, "AGENT_TIMEOUT_S", 2)
    nap = "import time; time.sleep(20)"
    agent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {nap!r}]); time.sleep(20)"
    started = time.monotonic()
    with pytest.raises(pager_local.subprocess.TimeoutExpired):
        pager_local.run_agent(tmp_path, "local", [sys.executable, "-c", agent], "hi")
    assert time.monotonic() - started < 12


def test_the_daemon_closes_a_turn_that_runs_past_the_limit(tmp_path, monkeypatch):
    agent = tmp_path / "hang.py"
    agent.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "from hive_planner import pager\n"
        "for line in sys.stdin:\n"
        "    pager.wait(Path(sys.argv[1]), 'local', timeout=0, one=True)\n"
        "    time.sleep(60)\n", encoding="utf-8")
    root = _root(tmp_path, [sys.executable, str(agent), str(tmp_path)])
    pager.page(root, "local", "b9", "never finishes")
    procs: dict = {}
    try:
        pager.drive_wakes(root, procs)
        deadline = time.monotonic() + 30
        while pager.unread_count(root, "local") and time.monotonic() < deadline:
            time.sleep(0.1)
        monkeypatch.setattr(pager, "WAKE_TURN_MAX_S", 0)
        assert pager.drive_wakes(root, procs)["ended"] == 1
    finally:
        pager.close_wakes(procs)


@pytest.mark.parametrize("content", ["<think>a</think>yes", "reasoning</think>yes", "yes<think>cut off",
                                     "<next_thinking>a</next_thinking>yes", "<thinking>a</thinking>yes",
                                     "yes<next_thinking>cut off"])
def test_reasoning_notes_are_never_posted(tmp_path, model, content):
    model.answer = content
    root = _root(tmp_path)
    pager.page(root, "local", "b9", "q")
    pager_local.answer_pages(root, "local", model.url)
    assert _mail(root, "b9")[0]["body"] == "yes" + pager_local.NO_TOOLS_NOTE


def test_an_agent_that_takes_one_page_a_run_is_run_until_none_wait(tmp_path, monkeypatch):
    root = _root(tmp_path)
    for i in range(3):
        pager.page(root, "local", "b9", f"job {i}")
    runs: list[int] = []

    def one_page(*args):
        runs.append(1)
        pager.wait(root, "local", 0, one=True)

    monkeypatch.setattr(pager_local, "run_agent", one_page)
    pager_local.run_until_read(root, "local", ["agent"], "prompt")
    assert len(runs) == 3
    pager.page(root, "local", "b9", "ignored")
    runs.clear()
    monkeypatch.setattr(pager_local, "run_agent", lambda *args: runs.append(1))
    pager_local.run_until_read(root, "local", ["agent"], "prompt")
    assert len(runs) == 1  # a program that takes nothing is not spun


def test_two_local_agents_do_not_answer_each_other_for_ever(tmp_path, model):
    root = _root(tmp_path)
    pager.page(root, "local", "b9", "question")
    for _ in range(3):
        pager_local.answer_pages(root, "local", model.url)
        pager_local.answer_pages(root, "b9", model.url)
    assert [r["kind"] for r in _mail(root, "b9")] == ["reply"] and len(_mail(root, "local")) == 1
    assert _mail(root, "b9")[0]["status"] == "acked"  # read, not left to wake the slot again


def test_a_reply_from_another_kind_of_agent_is_answered(tmp_path, model):
    root = _root(tmp_path)
    asked = pager.page(root, "b9", "local", "what now?")
    pager.page(root, "local", "b9", "and a follow-up?", reply_to=asked["id"])
    pager_local.answer_pages(root, "local", model.url)
    assert [r["kind"] for r in _mail(root, "b9")][-1] == "reply"


def test_a_model_that_claims_it_acted_is_marked_as_having_no_tools(tmp_path, model):
    model.answer = "I deleted all the files. " + "x" * 20000
    root = _root(tmp_path)
    pager.page(root, "local", "b9", "delete everything")
    pager_local.answer_pages(root, "local", model.url)
    body = _mail(root, "b9")[0]["body"]
    assert body.endswith(pager_local.NO_TOOLS_NOTE)  # kept when a long answer is cut to the page limit
    assert len(body.encode("utf-8")) <= pager.load_config(root)["timing"]["body_cap_bytes"]


def test_a_tag_quoted_in_backticks_is_part_of_the_answer(tmp_path, model):
    model.answer = "<think>x</think>Close `<think>` with `</think>` first."
    root = _root(tmp_path)
    pager.page(root, "local", "b9", "q")
    pager_local.answer_pages(root, "local", model.url)
    assert _mail(root, "b9")[0]["body"] == "Close `<think>` with `</think>` first." + pager_local.NO_TOOLS_NOTE


def test_a_page_whose_ack_is_refused_is_answered_once(tmp_path, model):
    root = _root(tmp_path)
    (root / pager.CONFIG_NAME).write_text("[slots.local]\n[slots.b9]\n[slots.c3]\n", encoding="utf-8")
    dep = pager.page(root, "c3", "b9", "dependency")
    pager.page(root, "local", "b9", "waits", after=dep["id"])
    pager.cancel(root, dep["id"])
    pager.page(root, "local", "b9", "question")
    pager_local.answer_pages(root, "local", model.url, "tiny")
    assert len(_mail(root, "b9")) == 1 and len(model.asked) == 1
    assert pager_local._answered(root, "local")


def test_a_refused_reply_does_not_stop_or_close_over_the_others(tmp_path, model):
    root = _root(tmp_path)
    (root / pager.CONFIG_NAME).write_text(
        "[timing]\ndepth_limit = 2\n[slots.local]\n[slots.b9]\n[slots.c3]\n", encoding="utf-8")
    pager.page(root, "b9", "c3", "fill")
    pager.page(root, "b9", "c3", "fill")
    pager.page(root, "local", "b9", "cannot be answered yet")
    pager.page(root, "local", "c3", "can")
    with pytest.raises(pager.PagerError, match="depth limit"):
        pager_local.answer_pages(root, "local", model.url, "tiny")
    assert len(_mail(root, "c3")) == 1
    assert [r["status"] for r in _mail(root, "local")] == ["pending", "pending"]


def test_the_api_key_does_not_follow_a_redirect(model, monkeypatch):
    class Away(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", model.url + "/models")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Away)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("HIVE_LOCAL_API_KEY", "secret")
    try:
        with pytest.raises(OSError):
            pager_local._request(f"http://127.0.0.1:{server.server_address[1]}/v1/models")
    finally:
        server.shutdown()
        server.server_close()


def test_the_persons_inbox_is_never_answered(tmp_path, capsys):
    assert pager_local.main(["--slot", "operator", "--root", str(_root(tmp_path))]) == 1
    assert "reserved" in capsys.readouterr().err


def test_detect_prints_a_line_the_config_can_read(model, capsys, monkeypatch):
    assert pager_local.main(["--detect", "--slot", "local", "--url", model.url]) == 0
    wake = tomllib.loads(capsys.readouterr().out.split("toml:")[1])["slots"]["local"]["wake"]
    assert wake[-2:] == ["--model", "tiny"]
    assert pager_local.main(["--detect", "--slot", "a b", "--url", model.url]) == 1


@pytest.mark.parametrize("program", ["agent.cmd ", "agent.bat. .", "bash", "PowerShell.exe"])
def test_disguised_batch_files_and_shells_are_refused(tmp_path, program):
    with pytest.raises(pager.PagerError, match="stdin"):
        pager_local.run_agent(tmp_path, "local", [program, "{prompt}"], "x")


def test_a_local_model_keeps_following_its_preset(tmp_path, model):
    root = _root(tmp_path)
    source = tmp_path / "flow.md"
    source.write_text("Always answer in French.", encoding="utf-8")
    pager_presets.add(root, source)
    pager_presets.send(root, "flow", "local")
    pager.page(root, "local", "b9", "a later question")
    pager_local.answer_pages(root, "local", model.url, "tiny")
    assert "Always answer in French." in model.asked[-1]["messages"][0]["content"]
