"""Architectural guard: the feature pipeline must have no way around Member 3's RBAC read boundary."""
import re
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "src" / "feature_engineering"
SRC = PKG.parent

STORE_READ = re.compile(
    r"\b(?:silver|olap|oltp|vector_store|vector)\.(?:get_dataframe|query_table|get_employee_bundle|query_df|"
    r"get_point_in_time_snapshots|get_fairness_parity_by_shift|search|get_plan_details)\(")


def _code(path: Path) -> str:
    """Source without comments/docstring-free noise: strip full-line comments only."""
    return "\n".join(l for l in path.read_text(encoding="utf-8").splitlines() if not l.strip().startswith("#"))


def test_feature_package_never_reads_a_store_directly():
    assert [p.name for p in PKG.glob("*.py") if STORE_READ.search(_code(p))] == []


def test_feature_package_cannot_enter_trusted_access_or_touch_silver_store():
    offenders = []
    for p in PKG.glob("*.py"):
        text = _code(p)
        if re.search(r"^\s*(from|import)\s.*\b(trusted_access|SilverStore|read_boundary)\b", text, re.M) \
                or "trusted_access(" in text:
            offenders.append(p.name)
    assert offenders == []


def test_reader_requires_the_secure_access_service():
    import pytest
    from src.feature_engineering import GovernedFeatureDataReader

    with pytest.raises(ValueError):
        GovernedFeatureDataReader(access=None)


def test_feature_pipeline_does_not_run_as_admin():
    from src.feature_engineering.reader import FEATURE_PIPELINE_IDENTITY

    assert FEATURE_PIPELINE_IDENTITY.role == "FEATURE_PIPELINE"
    assert 'Identity(role="ADMIN"' not in _code(PKG / "demo.py")


def test_member3_allowlist_was_not_widened_for_member4():
    guard = (Path(__file__).parent / "test_member3_read_boundary.py").read_text(encoding="utf-8")
    assert "feature_engineering" not in guard


FEATURE_STORE_READ = re.compile(r"\.(?:get_online_features|get_offline_features|get_training_dataframe)\(")


def test_only_member4_reads_the_feature_store_directly():
    """Consumers outside Member 4 (Member 5's plan engine, a UI) must use GovernedFeatureAccess (RBAC + minimisation)."""
    offenders = [p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py")
                 if "feature_engineering" not in p.parts and FEATURE_STORE_READ.search(_code(p))]
    assert offenders == []


def test_the_guard_accepts_the_governed_reads_a_consumer_is_told_to_use():
    """The sanctioned Member 5 code must pass the guard above; only raw store reads may trip it."""
    sanctioned = (
        "features = GovernedFeatureAccess.for_project(app.access, root)\n"
        "now = features.get_features(identity, 'EMP101')\n"
        "then = features.get_features_as_of(identity, 'EMP101', '2026-12-07T09:00:00Z')\n"
    )
    assert FEATURE_STORE_READ.search(sanctioned) is None
    for raw in ("store.get_online_features('EMP101')", "ctx.state['feature_service'].store.get_offline_features(e, t)",
                "features._store.get_training_dataframe()"):
        assert FEATURE_STORE_READ.search(raw), raw
