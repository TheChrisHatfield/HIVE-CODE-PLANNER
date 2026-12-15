from __future__ import annotations

from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_cl_overlay_doc_links_resolve_from_deploy_paths() -> None:
    """CL plugin files live under .cursor/plugins/ — links must reach repo root, not .cursor/."""
    root = _repo_root()
    overlay = root / "src" / "hive_planner" / "vendor_templates" / "continual-learning"
    contract = root / "docs" / "cl-spec-integration.md"
    assert contract.is_file()

    deployed = root / ".cursor" / "plugins" / "hive-continual-learning"
    cases = (
        ("README.md", "../../../docs/cl-spec-integration.md"),
        ("WORKFLOW.md", "../../../docs/cl-spec-integration.md"),
        ("agents/agents-memory-updater.md", "../../../../docs/cl-spec-integration.md"),
        ("skills/continual-learning/SKILL.md", "../../../../../docs/cl-spec-integration.md"),
    )
    for rel, rel_link in cases:
        text = (overlay / rel).read_text(encoding="utf-8")
        assert f"]({rel_link})" in text, f"{rel} missing expected link {rel_link!r}"
        assert ((deployed / rel).parent / rel_link).resolve() == contract.resolve()
