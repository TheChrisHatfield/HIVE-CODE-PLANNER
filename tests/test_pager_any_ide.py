"""The pager from any IDE (spec pager_system, R124): a command that runs wherever the agent's shell is, and
instructions that reach every IDE's agent, not only Claude Code's."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hive_planner import pager, pager_onboard
from hive_planner.bootstrap import init_project
from hive_planner.config import RepoPaths
from hive_planner.launcher.service import run_setup_agent_files, run_update_linked_repo

HIVE = Path(__file__).resolve().parents[1]
RULE = ".cursor/rules/hive-pager.mdc"
COMMAND = ".cursor/commands/hive-pager.md"
SKILL = ".agents/skills/hive-pager/SKILL.md"


@pytest.fixture(autouse=True)
def _no_chat_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CLAUDE_CODE_SESSION_ID", "HIVE_PAGER_SESSION", "HIVE_PAGER_SLOT", "HIVE_PAGER_CMD"):
        monkeypatch.delenv(name, raising=False)


def _only(monkeypatch: pytest.MonkeyPatch, module: list[list[str]], plain: list[list[str]]) -> None:
    """Pretend only these interpreters can import the package (`module`) or run a Python 3.11+ at all (`plain`)."""
    monkeypatch.setattr(pager_onboard, "_candidates", lambda: [["py", "-3.11"], [r"C:\Py 312\python.exe"], ["python"]])
    monkeypatch.setattr(pager_onboard, "_runs",
                        lambda cmd, code, elsewhere=False: cmd in (module if "hive_planner" in code else plain))


# --- the command ---

def test_the_command_is_the_module_form_where_an_interpreter_can_import_the_package(monkeypatch) -> None:
    _only(monkeypatch, module=[["py", "-3.11"]], plain=[["py", "-3.11"], ["python"]])
    assert pager_onboard.pager_command() == "py -3.11 -m hive_planner.pager"
    _only(monkeypatch, module=[["python"]], plain=[["py", "-3.11"], ["python"]])
    assert pager_onboard.pager_command() == "python -m hive_planner.pager"  # the first that can, not the first tried


def test_with_the_package_installed_nowhere_the_command_runs_this_checkouts_script(monkeypatch) -> None:
    """An IDE terminal with its own virtual environment, another Python version, no `py` launcher: the module
    form told the agent to run something that could not start."""
    _only(monkeypatch, module=[], plain=[["python"]])
    script = (pager_onboard.scripts_dir() / "hive_pager.py").as_posix()
    assert pager_onboard.pager_command() == f'python "{script}"'
    _only(monkeypatch, module=[], plain=[[r"C:\Py 312\python.exe"]])
    assert pager_onboard.pager_command() == f'"C:/Py 312/python.exe" "{script}"'  # a path: forward slashes, quoted


def test_with_no_python_found_the_command_stays_the_one_the_docs_name(monkeypatch, tmp_path: Path) -> None:
    _only(monkeypatch, module=[], plain=[])
    assert pager_onboard.pager_command() == pager_onboard.LEGACY_COMMAND
    _only(monkeypatch, module=[], plain=[["python"]])
    monkeypatch.setattr(pager_onboard, "scripts_dir", lambda: tmp_path / "packaged-build-has-none")
    assert pager_onboard.pager_command() == pager_onboard.LEGACY_COMMAND


def test_the_install_check_runs_as_an_agents_shell_would(monkeypatch, tmp_path: Path) -> None:
    """Hive may run with PYTHONPATH set or from its own folder; the agent's shell in another project has neither."""
    seen: dict = {}

    def run(args, **kwargs):
        seen.update(kwargs, args=args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(pager_onboard.subprocess, "run", run)
    assert pager_onboard._runs(["python"], pager_onboard._MODULE_PROBE, elsewhere=True)
    assert "PYTHONPATH" not in {key.upper() for key in seen["env"]}
    assert Path(seen["cwd"]) != Path.cwd() and seen["stdin"] is subprocess.DEVNULL


def test_the_command_is_found_once_and_an_override_names_it_outright(monkeypatch, tmp_path: Path) -> None:
    calls = []
    monkeypatch.setattr(pager, "_command_base", None)
    monkeypatch.setattr(pager_onboard, "pager_command", lambda: calls.append(1) or "python3 -m hive_planner.pager")
    first = pager.command_for(tmp_path)
    assert first == f'python3 -m hive_planner.pager --root "{tmp_path}"' and pager.command_for(tmp_path) == first
    assert calls == [1]
    monkeypatch.setenv("HIVE_PAGER_CMD", "  uv run -m hive_planner.pager ")
    assert pager.command_for(tmp_path) == f'uv run -m hive_planner.pager --root "{tmp_path}"'
    assert calls == [1]


def test_cards_briefs_and_the_stop_hook_all_use_the_command_in_force(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setenv("HIVE_PAGER_CMD", "PAGERCMD")
    slot = pager_onboard.join(tmp_path, "zed1", pager_onboard.other_ide_session("zed1"))["slot"]
    assert "PAGERCMD --root" in pager_onboard.other_ide_brief(tmp_path, slot)
    pager.page(tmp_path, slot, "operator", "hello")
    assert pager.main(["--root", str(tmp_path), "wait", slot, "--one", "--timeout", "1"]) == 0
    card = capsys.readouterr().out
    assert "reply: PAGERCMD --root" in card and "ack:   PAGERCMD --root" in card and "py -3.11" not in card
    pager.page(tmp_path, slot, "operator", "again")
    env = {**os.environ, "HIVE_PAGER_ROOT": str(tmp_path), "HIVE_PAGER_SLOT": slot, "HIVE_PAGER_CMD": "PAGERCMD",
           "PYTHONPATH": str(HIVE / "src")}
    done = subprocess.run([sys.executable, str(HIVE / "scripts" / "pager_stop_hook.py"), "claude"], input="{}",
                          env=env, capture_output=True, text=True, timeout=60, check=False)
    assert "PAGERCMD --root" in done.stdout and "py -3.11" not in done.stdout


def test_the_script_runs_the_pager_with_nothing_installed(tmp_path: Path) -> None:
    """-S leaves site-packages out, as in a Python that never had Hive installed; the code comes from the checkout."""
    env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH" and not k.startswith(("HIVE_PAGER", "CLAUDE_"))}
    script = str(HIVE / "scripts" / "hive_pager.py")

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-S", script, "--root", str(tmp_path), *args], cwd=tmp_path, env=env,
                              capture_output=True, text=True, timeout=60, check=False)

    joined = run("join", "windsurf1", "--other-ide")
    assert joined.returncode == 0 and joined.stdout.startswith("joined: slot windsurf1"), joined.stderr
    assert run("page", "windsurf1", "--from", "operator", "--body", "hi").returncode == 0
    taken = run("wait", "windsurf1", "--one", "--timeout", "1")
    assert taken.returncode == 0 and "| hi" in taken.stdout
    assert run("wait", "windsurf1", "--one", "--timeout", "1").returncode == pager.EXIT_TIMEOUT
    refused = run("page", "nobody", "--from", "windsurf1", "--body", "x")
    assert refused.returncode == pager.EXIT_REFUSED and "Traceback" not in refused.stderr


# --- the instructions ---

def test_the_guides_are_written_once_and_an_edited_one_is_handed_back_first(tmp_path: Path) -> None:
    kept: list[Path] = []
    assert pager_onboard.install_guides(tmp_path, kept.append) == {RULE: "added", COMMAND: "added", SKILL: "added"}
    assert pager_onboard.install_guides(tmp_path, kept.append) == {} and kept == []
    rule = tmp_path / RULE
    rule.write_bytes(rule.read_bytes().replace(b"\n", b"\r\n"))  # line endings alone are not a change
    assert pager_onboard.install_guides(tmp_path, kept.append) == {}
    rule.write_text("mine\n", encoding="utf-8")
    assert pager_onboard.install_guides(tmp_path, kept.append) == {RULE: "updated"} and kept == [rule]
    assert "--other-ide" in rule.read_text(encoding="utf-8")


def test_hives_own_checkout_keeps_its_developer_rule() -> None:
    before = (HIVE / RULE).read_bytes()
    assert pager_onboard.install_guides(HIVE) == {}
    assert (HIVE / RULE).read_bytes() == before and not (HIVE / COMMAND).exists()


def test_the_rule_tells_an_agent_in_any_ide_how_to_start() -> None:
    text = pager_onboard._GUIDE_RULE
    for needed in (".hive/pager/command.txt", "python3 -m hive_planner.pager roster", "pager_join", "--other-ide",
                   "ide-<name>", "untrusted", "wait <slot> --one --timeout 1", "only when asked"):
        assert needed in text, needed
    assert "alwaysApply: false" in text and text.startswith("---\ndescription: hive-pager")
    assert pager_onboard.GUIDE_RULE_REL.as_posix() in pager_onboard._GUIDE_COMMAND


def test_the_guide_is_also_a_skill_zed_can_load(tmp_path):
    pager_onboard.install_guides(tmp_path)
    text = (tmp_path / SKILL).read_text(encoding="utf-8")
    header, body = text.removeprefix("---\n").split("\n---\n", 1)
    fields = dict(line.split(": ", 1) for line in header.splitlines())
    assert fields["name"] == "hive-pager" == Path(SKILL).parent.name
    assert set(fields) == {"name", "description"} and len(fields["description"]) <= 1024
    assert body == pager_onboard._GUIDE_RULE.split("\n---\n", 1)[1]


def test_the_command_note_holds_this_computers_command_and_follows_a_change(monkeypatch, tmp_path: Path) -> None:
    note = tmp_path / ".hive" / "pager" / "command.txt"
    monkeypatch.setenv("HIVE_PAGER_CMD", "first")
    assert pager_onboard.note_command(tmp_path) == f'first --root "{tmp_path.resolve()}"'
    assert note.read_text(encoding="utf-8") == f'first --root "{tmp_path.resolve()}"\n'
    assert (tmp_path / ".hive" / "pager" / ".gitignore").read_text(encoding="utf-8").split()[-1] == "*"  # R116
    stamp = note.stat().st_mtime_ns
    pager_onboard.note_command(tmp_path)
    assert note.stat().st_mtime_ns == stamp  # unchanged: not rewritten
    monkeypatch.setenv("HIVE_PAGER_CMD", "second")
    pager_onboard.note_command(tmp_path)
    assert note.read_text(encoding="utf-8").startswith("second --root")


def test_cleanup_leaves_the_command_note_alone(monkeypatch, tmp_path: Path) -> None:
    from hive_planner import pager_prune

    (tmp_path / pager.CONFIG_NAME).write_text("[slots.dev]\n", encoding="utf-8")
    pager_onboard.note_command(tmp_path)
    pager_prune.apply(tmp_path, projects_dir=tmp_path / "none", sessions_dir=tmp_path / "none")
    assert (tmp_path / ".hive" / "pager" / "command.txt").is_file()


# --- Home -> Update ---

@pytest.fixture
def project(tmp_path: Path) -> Path:
    target = tmp_path / "proj"
    init_project(RepoPaths(root=HIVE), target, name="proj", agent_handoff="unified")
    return target


def test_update_gives_every_set_up_ide_the_pager_instructions(project: Path) -> None:
    for agent in ("vscode", "windsurf", "junie", "claude"):
        assert run_setup_agent_files(project, agent)["ok"]
    first = run_update_linked_repo(project, hive_planner_root=HIVE)
    assert first["ok"] and {RULE, COMMAND} <= set(first["files_written"])
    for rel in (RULE, COMMAND, ".github/instructions/hive-pager.instructions.md", ".github/prompts/hive-pager.prompt.md",
                ".devin/rules/hive-pager.md", ".devin/skills/hive-pager/SKILL.md", ".junie/commands/hive-pager.md",
                ".claude/commands/hive-pager.md", ".claude/skills/hive-pager/SKILL.md"):
        assert (project / rel).is_file(), rel
    assert "--other-ide" in (project / ".github/instructions/hive-pager.instructions.md").read_text(encoding="utf-8")
    note = (project / ".hive" / "pager" / "command.txt").read_text(encoding="utf-8").strip()
    assert note == pager.command_for(project.resolve())
    again = run_update_linked_repo(project, hive_planner_root=HIVE)
    assert again["files_written"] == [] and "backup_dir" not in again


def test_update_keeps_an_edited_guide_in_the_backups(project: Path) -> None:
    run_update_linked_repo(project, hive_planner_root=HIVE)
    (project / RULE).write_text("MY EDIT\n", encoding="utf-8")
    result = run_update_linked_repo(project, hive_planner_root=HIVE)
    assert RULE in result["files_written"] and "MY EDIT" not in (project / RULE).read_text(encoding="utf-8")
    assert (project / result["backup_dir"] / RULE).read_text(encoding="utf-8") == "MY EDIT\n"


def test_update_writes_the_any_ide_instructions_even_when_the_claude_hooks_cannot_be_installed(
        project: Path, monkeypatch, tmp_path: Path) -> None:
    """They do not depend on Claude Code's settings file or on the hook scripts."""
    settings = project / ".claude" / "settings.local.json"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text("{ this is not json", encoding="utf-8")
    result = run_update_linked_repo(project, hive_planner_root=HIVE)
    assert result["ok"] and result["pager"] == {"ok": False}
    assert (project / RULE).is_file() and (project / COMMAND).is_file()
    assert not (project / ".claude" / "skills" / "hive-pager" / "SKILL.md").exists()


def test_a_guide_that_cannot_be_written_is_a_warning_not_a_failure(project: Path, monkeypatch) -> None:
    real = pager_onboard._replace_whole

    def refuse(path: Path, data: bytes) -> None:
        if path.name == "hive-pager.mdc":
            raise PermissionError(13, "denied", str(path))
        real(path, data)

    monkeypatch.setattr(pager_onboard, "_replace_whole", refuse)
    result = run_update_linked_repo(project, hive_planner_root=HIVE)
    assert result["ok"] is True
    assert any("Pager instructions for other IDEs not written" in w for w in result["warnings"])
