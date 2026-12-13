"""A packaged build finds the pager's hook scripts in the checkout it sits in (R121)."""

from __future__ import annotations

from pathlib import Path

from hive_planner import pager_onboard

CHECKOUT = Path(__file__).resolve().parents[1]


def _frozen(monkeypatch, exe: Path) -> None:
    monkeypatch.setattr(pager_onboard.sys, "frozen", True, raising=False)
    monkeypatch.setattr(pager_onboard.sys, "executable", str(exe))


def test_a_build_inside_a_checkout_uses_its_hook_scripts(monkeypatch) -> None:
    _frozen(monkeypatch, CHECKOUT / "dist" / "HivePlannerPortable" / "HivePlanner.exe")

    assert pager_onboard.scripts_dir() == CHECKOUT / "scripts"
    for script, _args, _extra in pager_onboard.HOOK_SCRIPTS.values():
        assert (pager_onboard.scripts_dir() / script).is_file()


def test_a_build_outside_any_checkout_looks_beside_itself(monkeypatch, tmp_path: Path) -> None:
    _frozen(monkeypatch, tmp_path / "HivePlanner.exe")

    assert pager_onboard.scripts_dir() == Path(pager_onboard.__file__).resolve().parents[2] / "scripts"
