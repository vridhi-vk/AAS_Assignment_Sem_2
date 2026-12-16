"""Segregation guard: each member's code stays in its own package and dependencies only point downstream.

    data_ingestion (M2)  <->  data_governance (M3)     known, pre-existing coupling (pinned below, not widened)
    feature_engineering (M4) -> data_governance, data_ingestion (a few named modules only)
    plan_engine (M5)         -> data_governance, feature_engineering (public contracts), one M2 exception class
    run_pipeline.py          -> may import all four; nothing may import it
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Set, Tuple

SRC = Path(__file__).resolve().parents[1] / "src"
PACKAGES = ("data_ingestion", "data_governance", "feature_engineering", "plan_engine", "observability")


def _absolute_src_imports(path: Path) -> Set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))  # some files carry a UTF-8 BOM
    found: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and node.module.split(".")[0] == "src":
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(a.name for a in node.names if a.name.split(".")[0] == "src")
    return found


def _imports_by_file(package: str) -> Dict[Path, Set[str]]:
    return {p: _absolute_src_imports(p) for p in (SRC / package).rglob("*.py")}


def _importers_of(package: str, target_prefixes: Tuple[str, ...]) -> Set[str]:
    hits = set()
    for path, mods in _imports_by_file(package).items():
        if any(m == t or m.startswith(t + ".") for m in mods for t in target_prefixes):
            hits.add(path.relative_to(SRC).as_posix())
    return hits


def test_src_top_level_contains_only_the_member_packages_and_two_entry_scripts():
    entries = {p.name for p in SRC.iterdir() if p.name != "__pycache__"}
    assert entries == {*PACKAGES, "__init__.py", "check_config.py", "run_pipeline.py"}


def test_upstream_packages_never_import_feature_engineering_or_the_runner():
    for package in ("data_ingestion", "data_governance"):
        assert _importers_of(package, ("src.feature_engineering", "src.run_pipeline", "src.plan_engine")) == set(), package
    assert _importers_of("feature_engineering", ("src.plan_engine",)) == set()


def test_observability_is_self_contained():
    used = {m for mods in _imports_by_file("observability").values() for m in mods}
    assert {m for m in used if m.split(".")[1] != "observability"} == set()


def test_plan_engine_reaches_other_members_only_through_public_contracts():
    used = {m for mods in _imports_by_file("plan_engine").values() for m in mods}
    allowed_exact = {
        "src.data_governance.composition", "src.data_governance.secure_access",
        "src.feature_engineering",                    # GovernedFeatureAccess (the governed read path)
        "src.data_ingestion.storage.oltp_store",      # ScheduleEventConflict only; writes go through the passed-in store
    }
    foreign = {m for m in used if m.split(".")[1] != "plan_engine"}
    assert foreign <= allowed_exact, f"Member 5 reaches into other members' internals: {foreign - allowed_exact}"
    assert "src.run_pipeline" not in used


def test_feature_engineering_does_not_import_the_runner_or_ingestion_internals():
    assert _importers_of("feature_engineering", ("src.run_pipeline",)) == set()
    allowed_ingestion = {"src.data_ingestion.storage.vector_store", "src.data_ingestion.utils.audit_logger"}
    used = {m for mods in _imports_by_file("feature_engineering").values() for m in mods
            if m.split(".")[1:2] == ["data_ingestion"]}
    assert used <= allowed_ingestion, f"unexpected Member 2 imports from Member 4: {used - allowed_ingestion}"


def test_feature_engineering_reaches_governance_only_through_public_contracts():
    allowed = {
        "src.data_governance.checkpoint", "src.data_governance.composition",
        "src.data_governance.readiness", "src.data_governance.secure_access",
    }
    used = {m for mods in _imports_by_file("feature_engineering").values() for m in mods
            if m.split(".")[1:2] == ["data_governance"]}
    assert used <= allowed, f"Member 4 reaches into Member 3 internals: {used - allowed}"


def test_nothing_imports_the_runner():
    for package in PACKAGES:
        assert _importers_of(package, ("src.run_pipeline",)) == set(), package


def test_known_ingestion_to_governance_coupling_is_pinned():
    """Member 2's pipeline calls Member 3's audit/context/versioning helpers directly (pre-existing design).
    Pinned so it cannot silently grow; shrinking it (dependency injection) is a Member 2 / Member 3 decision."""
    assert _importers_of("data_ingestion", ("src.data_governance",)) == {
        "data_ingestion/ingestion/pipeline.py",
        "data_ingestion/demo_member2.py",
    }
