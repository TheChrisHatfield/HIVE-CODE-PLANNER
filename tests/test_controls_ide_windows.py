"""Controls Execute and Install CodeSpec see every IDE: its open windows and its install."""

from __future__ import annotations

from pathlib import Path

import pytest

from hive_planner.launcher import ide_targets, ide_windows
from hive_planner.launcher.chat_target import execute_controls
from hive_planner.launcher.claude_chat_delivery import ClaudeChatTarget
from hive_planner.launcher.ide_windows import IdeWindow, title_parts, windows_showing
from hive_planner.launcher.service import CursorWorkspace, detect_front_ide_project

TEXT = "bug hunt: read .cursor/commands/bug-hunt.md and follow it to the end"


class Machine(ide_targets.Opener):
    """A computer with the editors, windows and programs a test names."""

    def __init__(self, *, on_path=(), folders=None, windows=(), editors=(), start_error=None) -> None:
        self.on_path = on_path
        self.folders = folders or {}
        self.open = list(windows)
        self.installed = list(editors)
        self.start_error = start_error
        self.ran: list[list[str]] = []
        self.links: list[str] = []
        self.started: list[str] = []
        self.focused: list[IdeWindow] = []

    def which(self, name):
        return f"C:/apps/{name}/bin/{name}.cmd" if name in self.on_path else None

    def locate(self, key):
        return self.folders.get(key)

    def editors(self):
        return self.installed

    def windows(self):
        return self.open

    def focus(self, window):
        self.focused.append(window)
        return True

    def start(self, key, repo):
        self.started.append(key)
        return self.start_error

    def run(self, args, cwd):
        self.ran.append(args)

    def open_link(self, url):
        self.links.append(url)

    def sleep(self, seconds):
        pass


@pytest.mark.parametrize(
    "key, title",
    [
        ("cursor", "app.py - My_Project - Cursor"),
        ("vscode", "● app.py - My_Project (Workspace) - Visual Studio Code"),
        ("zed", "My_Project — app.py"),
        ("pycharm", "My_Project – src/app.py"),
        ("visualstudio", "My_Project (Running) - Microsoft Visual Studio"),
        ("sublime", "C:\\code\\My_Project\\app.py (My_Project) - Sublime Text"),
    ],
)
def test_each_ides_title_names_its_project(tmp_path: Path, key: str, title: str) -> None:
    project = tmp_path / "My_Project"
    project.mkdir()
    window = IdeWindow(key, title)
    assert windows_showing(project, [IdeWindow(key, "other - App"), window]) == [window]


def test_a_solution_or_idea_name_counts_as_the_project(tmp_path: Path) -> None:
    project = tmp_path / "repo"
    (project / ".idea").mkdir(parents=True)
    (project / ".idea" / ".name").write_text("Shown Name", encoding="utf-8")
    (project / "Product.sln").write_text("", encoding="utf-8")
    for title in ("Product - Microsoft Visual Studio", "Shown Name – app.py"):
        assert windows_showing(project, [IdeWindow("x", title)])
    assert not windows_showing(project, [IdeWindow("x", "repository - Cursor")])
    # a remote window of the same name is another computer's folder
    assert not windows_showing(project, [IdeWindow("vscode", "a.py - repo [SSH: host] - Visual Studio Code")])
    assert windows_showing(project, [IdeWindow("vscode", "repo - Visual Studio Code [Administrator]")])


def test_open_windows_come_first_then_new_chats_then_the_other_ides(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    machine = Machine(
        on_path=("cursor", "zed"),
        windows=[IdeWindow("pycharm", "proj – a.py"), IdeWindow("zed", "proj — b"), IdeWindow("windsurf", "x")],
        editors=("cursor", "zed", "pycharm", "visualstudio"),
    )
    listed = ide_targets.chat_entries(repo, machine)
    assert list(listed.values()) == [
        "ide:paste:pycharm", "ide:paste:zed", "ide:zed", "ide:cursor",
        "ide:paste:visualstudio", "ide:copy",
    ]
    assert list(listed)[0] == "PyCharm: open window (paste)"


def test_an_editor_off_path_is_found_in_its_install_folder(tmp_path: Path) -> None:
    (tmp_path / "VS Code" / "bin").mkdir(parents=True)
    cli = tmp_path / "VS Code" / "bin" / "code.cmd"
    cli.write_text("", encoding="utf-8")
    machine = Machine(folders={"vscode": str(tmp_path / "VS Code" / "Code.exe"), "zed": "C:/Zed/zed.exe"})
    assert list(ide_targets.chat_entries(tmp_path, machine).values()) == ["ide:vscode", "ide:zed", "ide:copy"]
    assert ide_targets.send("ide:vscode", tmp_path, TEXT, machine)[0] == "opened"
    assert machine.ran[0] == [str(cli), "."]


def test_vs_code_without_its_command_line_tool_has_no_new_chat_entry(tmp_path: Path) -> None:
    machine = Machine(folders={"vscode": str(tmp_path / "Code.exe")}, editors=("vscode",))
    assert list(ide_targets.chat_entries(tmp_path, machine).values()) == ["ide:paste:vscode", "ide:copy"]


def test_an_open_window_is_brought_forward_and_nothing_is_reported_sent(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    window = IdeWindow("rider", "proj – a.cs", 7)
    machine = Machine(windows=[window])
    outcome, why = ide_targets.send("ide:paste:rider", repo, TEXT, machine)
    assert outcome == "copied" and why == "The Rider window on this project was brought forward."
    assert machine.focused == [window] and machine.started == []


def test_without_a_window_the_ide_opens_the_project(tmp_path: Path) -> None:
    machine = Machine(folders={"windsurf": "C:/w/Windsurf.exe"})
    assert ide_targets.send("ide:paste:windsurf", tmp_path, TEXT, machine)[0] == "copied"
    assert machine.started == ["windsurf"]
    machine.start_error = "no"
    assert ide_targets.send("ide:paste:windsurf", tmp_path, TEXT, machine)[0] == "failed"
    assert ide_targets.send("ide:paste:clion", tmp_path, TEXT, machine)[0] == "not_found"
    assert ide_targets.send("ide:paste:nonsense", tmp_path, TEXT, machine)[0] == "not_found"


def test_a_new_link_chat_goes_to_the_projects_own_window(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    window = IdeWindow("cursor", "proj - Cursor", 3)
    machine = Machine(on_path=("cursor",), windows=[IdeWindow("cursor", "other - Cursor", 2), window])
    assert ide_targets.send("ide:cursor", repo, TEXT, machine)[0] == "opened"
    assert machine.focused == [window] and len(machine.links) == 1


def _workspace(path: Path, source: str) -> CursorWorkspace:
    path.mkdir(exist_ok=True)
    return CursorWorkspace(path=str(path), name=path.name, location=str(path.parent), exists=True,
                           hive_ready=False, has_cursor_dir=False, has_git=False, source=source)


def test_codespec_takes_the_project_in_the_front_ide_window(tmp_path: Path) -> None:
    web = _workspace(tmp_path / "web", "cursor")
    game = _workspace(tmp_path / "game", "rider")
    windows = [IdeWindow("rider", "game – Player.cs"), IdeWindow("cursor", "web - Cursor")]
    found = detect_front_ide_project(windows=windows, workspaces=[web, game])
    assert found is game
    assert detect_front_ide_project(windows=windows[1:], workspaces=[web, game]) is web


def test_codespec_falls_back_to_the_active_project_then_the_newest(tmp_path: Path) -> None:
    web = _workspace(tmp_path / "web", "vscode")
    (tmp_path / "active").mkdir()
    found = detect_front_ide_project(hive_active=str(tmp_path / "active"), windows=[], workspaces=[web])
    assert Path(found.path).name == "active"
    assert detect_front_ide_project(windows=[], workspaces=[web]) is web
    assert detect_front_ide_project(windows=[], workspaces=[]) is None
    # a window on the active project counts even when no IDE lists it as recent
    seen = detect_front_ide_project(hive_active=str(tmp_path / "active"),
                                    windows=[IdeWindow("zed", "active — x")], workspaces=[web])
    assert Path(seen.path).name == "active"


def test_listing_the_windows_of_this_computer_does_not_fail() -> None:
    for window in ide_windows.open_windows():
        assert window.key and window.title
    assert title_parts("") == set()


def test_execute_to_an_ide_window_copies_the_command_and_is_not_called_sent(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    for command in ("bug-hunt.md", "implementation-loop.md", "agnostic-loop.md"):
        path = repo / ".cursor" / "commands" / command
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    machine = Machine(windows=[IdeWindow("goland", "proj – main.go", 4)])
    target = ide_targets.chat_entries(repo, machine)["GoLand: open window (paste)"]
    for loop, command in (("CodeSpec", "implementation-loop"), ("Agnostic loop", "agnostic-loop")):
        adapter = ClaudeChatTarget(opener=machine)
        assert execute_controls(loop, target, repo, adapter) == "copied"
        assert f"{command}.md" in adapter.clipboard and "GoLand" in adapter.reason


@pytest.mark.parametrize(
    "name, title, shown",
    [
        ("Hive - Planner", "a.py - Hive - Planner - Cursor", True),
        ("App (Project)", "App (Project) - Cursor", True),
        ("proj", "a.py (proj) - Sublime Text (UNREGISTERED)", True),
        ("Cursor", "a.py - other - Cursor", False),
        ("Insiders", "a.py - x - Visual Studio Code - Insiders", False),
        ("zed", "zed - Cursor", True),
    ],
)
def test_awkward_folder_names(name: str, title: str, shown: bool) -> None:
    assert (name.casefold() in title_parts(title)) is shown


@pytest.mark.parametrize("key, program", [("cursor", "C:/c/Cursor.exe"), ("windsurf", "C:/w/Windsurf.exe")])
def test_the_real_opener_starts_the_picked_ide_on_the_project(tmp_path: Path, monkeypatch, key, program) -> None:
    from hive_planner.launcher import ide_projects, service

    started = []
    monkeypatch.setattr(service.subprocess, "Popen", lambda cmd, **kwargs: started.append((cmd, kwargs)))
    monkeypatch.setattr(service, "find_cursor_executable", lambda config=None: "C:/c/Cursor.exe")
    monkeypatch.setattr(service, "resolve_cursor_cli_launch", lambda exe: ([exe], {}))
    monkeypatch.setattr(service, "_cursor_launch_prefix_error", lambda prefix: "")
    monkeypatch.setattr(ide_projects, "find_editor_program", lambda wanted: program)
    monkeypatch.setenv("VSCODE_IPC_HOOK", "x")
    assert ide_targets.Opener().start(key, tmp_path) is None
    cmd, kwargs = started[0]
    assert cmd[0] == program and cmd[-1] == str(tmp_path.resolve() if key == "cursor" else tmp_path)
    assert ("--classic" in cmd) is (key == "cursor")
    assert "VSCODE_IPC_HOOK" not in kwargs["env"]
