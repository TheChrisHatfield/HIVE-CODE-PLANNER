"""R140: the Auto organization part of the pager card."""

from __future__ import annotations

from pathlib import Path

import pytest

from hive_planner import pager
from hive_planner.launcher import pager_panel_org as org_ui


@pytest.fixture
def section(tmp_path: Path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    app.withdraw()
    from hive_planner.launcher.pager_panel import PagerPanel

    (tmp_path / pager.CONFIG_NAME).write_text("[slots.lead]\n", encoding="utf-8")
    said: list[str] = []
    answers = {"yes": True}
    monkeypatch.setattr(org_ui.messagebox, "showwarning", lambda title, text: said.append(text))
    monkeypatch.setattr(org_ui.messagebox, "askyesno", lambda title, text: said.append(text) or answers["yes"])
    panel = PagerPanel(lambda: tmp_path)
    panel.build_controls(app).pack()
    app.update()
    panel.snap = {"root": str(tmp_path)}  # as loaded: the card shows this project
    yield app, panel.org, said, answers, tmp_path
    app.destroy()


def _wait(app, org) -> None:
    for _ in range(200):
        app.update()
        if not org.running:
            return
        app.after(20)
    raise AssertionError("the run did not end")


def test_it_starts_with_five_agents_and_the_standard_roles(section) -> None:
    _app, org, said, _answers, _root = section
    assert org.agents.get() == "5" and org.squads.get() == "0"
    org.on_preview()
    import re
    assert re.search(r"5 agents: \w+ \(orchestrator\), \w+ \(spec-writer\), \w+ \(miner\), \w+ \(builder\), \w+ \(worker-1\)", org.status.get()) and said == []


def test_two_editors_of_one_label_both_stay_choosable(section, monkeypatch) -> None:
    app, org, _said, _answers, _root = section
    twice = {"zed": {"label": "Zed"}, "mine": {"label": "Zed"}}
    monkeypatch.setattr(org_ui.chat_opener, "load_recipes", lambda: twice)
    again = org_ui.OrgSection(org.panel, app)
    assert again.editors == {"Zed": "zed", "Zed (mine)": "mine"}


def test_a_document_fills_the_roles_and_the_box_can_change_them(section, monkeypatch) -> None:
    _app, org, _said, _answers, root = section
    doc = root / "plan.md"
    doc.write_text("| Role | Job | May write |\n|---|---|---|\n| `<lead>` | Leads | Log |\n", encoding="utf-8")
    monkeypatch.setattr(org_ui.filedialog, "askopenfilename", lambda **k: str(doc))
    org.on_document()
    assert org.roles_box.get("1.0", "end").strip() == "lead: Leads" and org.doc_name.get() == "plan.md"
    org.roles_box.insert("end", "\nQA Tester: checks")
    seats = org.plan().seats
    assert [s.slot for s in seats[:3]] == ["orchestrator", "lead", "qa-tester"] and seats[1].writes == "Log"


def test_roles_typed_as_a_list_are_read_as_names() -> None:
    roles = org_ui.roles_from("- miner: a\n2. QA/Tester: b\n**Lead**: c\nCoder: d", [])
    assert [r.name for r in roles] == ["miner", "qa-tester", "lead", "worker"]


def test_another_project_does_not_get_this_ones_document(section, monkeypatch) -> None:
    _app, org, said, answers, root = section
    doc = root / "plan.md"
    doc.write_text("| Role | Job |\n|---|---|\n| lead | Leads |\n", encoding="utf-8")
    monkeypatch.setattr(org_ui.filedialog, "askopenfilename", lambda **k: str(doc))
    org.on_document()
    answers["yes"] = False
    org.on_start()
    assert "Document sent to every agent: plan.md" in said[-1] and f"Project: {root.name}" in said[-1]
    org.panel._project = str(root)
    org.panel._apply({**org.panel.snap, "root": str(root / "other"), "error": "x"}, force=True)
    assert org.document is None and "lead" not in org.roles_box.get("1.0", "end")


def test_a_bad_count_is_said_and_nothing_starts(section) -> None:
    _app, org, said, _answers, _root = section
    org.agents.set("many")
    org.on_start()
    assert "whole numbers" in said[-1] and not org.running


def test_nothing_is_typed_while_the_card_shows_another_project(section, monkeypatch) -> None:
    _app, org, said, _answers, root = section
    monkeypatch.setattr(org.panel, "root_of", lambda: root / "other")
    monkeypatch.setattr(org.panel, "refresh", lambda **k: None)
    org.on_start()
    assert "project changed" in said[-1] and not org.running


@pytest.mark.parametrize("roles,agents,said_part", [
    ("operator: x", "3", "kept for the pager"), ("miner: a\nminer: b", "3", "two seats"), ("miner: a", "40", "between 2 and 24"),
])
def test_a_plan_that_cannot_be_made_is_said_on_the_card(section, roles, agents, said_part) -> None:
    _app, org, said, _answers, _root = section
    org.roles_box.delete("1.0", "end")
    org.roles_box.insert("1.0", roles)
    org.agents.set(agents)
    org.on_preview()
    org.on_start()
    assert said_part in said[-1] and not org.running


def test_no_means_nothing_is_typed_and_yes_runs_and_reports(section, monkeypatch) -> None:
    app, org, said, answers, root = section
    ran: list[tuple] = []

    def fake(root_, plan, opener, *, document, report, notice):
        report("1/5: opening")
        ran.append((root_, len(plan.seats), document))
        return {"ok": False, "error": "miner did not join"}

    monkeypatch.setattr(org_ui.pager_org, "start", fake)
    answers["yes"] = False
    org.on_start()
    assert ran == [] and "Press Esc to stop" in said[-1]
    answers["yes"] = True
    org.on_start()
    _wait(app, org)
    assert ran == [(root, 5, None)] and org.status.get() == "miner did not join"
    assert str(org.start_button.cget("state")) == "normal"

    monkeypatch.setattr(org_ui.pager_org, "start", lambda *a, **k: {"ok": True})
    org.on_start()
    _wait(app, org)
    assert org.status.get().startswith("The team is ready.")

    monkeypatch.setattr(org.panel, "refresh", lambda **k: None)
    monkeypatch.setattr(org.panel, "root_of", lambda: root / "other")  # switched while it ran
    org.run(lambda report: {"ok": True}, root)
    _wait(app, org)
    assert org.status.get().startswith(f"{root.name}: The team is ready.")
