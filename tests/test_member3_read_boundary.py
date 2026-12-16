"""Read-boundary hardening: application reads cannot bypass SecureDataAccessService (RBAC bypass review)."""
import re
from pathlib import Path

import pytest

from src.data_governance.composition import build_secured_application
from src.data_governance.read_boundary import DirectAccessDenied, is_sealed, trusted_access
from src.data_governance.secure_access import AccessDenied, Identity, SecureDataAccessService

from tests.conftest import AS_OF, build_project, run_pipeline

SRC = Path(__file__).resolve().parents[1] / "src"
SNAPSHOT_AS_OF = "2099-12-31T23:59:59Z"

PLAN = {
    "plan": {"plan_id": "PLAN-EMP101", "employee_id": "EMP101", "track": "ONBOARDING",
             "target_role_or_poc": "JD-AI-ENG@v2.0", "weekly_bandwidth_hours": 6.0, "total_estimated_hours": 16.0,
             "start_date": "2026-12-07", "target_end_date": "2026-12-28", "dataset_version": "v2.0.0"},
    "module_items": [{"plan_item_id": "ITEM-1", "module_id": "MOD-GIT-101", "sequence_order": 1, "prerequisites": [],
                      "estimated_hours": 3.0, "scheduled_start_date": "2026-12-07",
                      "scheduled_end_date": "2026-12-10", "evaluation_checkpoint_date": "2026-12-11"}],
    "evaluation_criteria": [{"eval_criteria_id": "EVAL-1", "plan_item_id": "ITEM-1", "rubric_id": "RUB-GIT-101",
                             "practical_task_spec": "Spec", "pass_threshold": 80.0,
                             "designated_reviewer_role": "REPORTING_MANAGER"}],
}


@pytest.fixture(scope="module")
def sealed(tmp_path_factory):
    """Pipeline run with the read boundary enforced from construction (ingestion itself must still work)."""
    run = run_pipeline(build_project(tmp_path_factory.mktemp("m3_sealed")), enforce_read_boundary=True)
    pipeline = run["pipeline"]
    with trusted_access():  # only the setup uses the trusted path
        pipeline.oltp.save_plan(**PLAN)
    run["service"] = SecureDataAccessService.from_pipeline(pipeline)
    return run


def test_ingestion_still_builds_every_layer_when_the_boundary_is_enforced(sealed):
    summary = sealed["summary"]
    assert summary["olap_loaded_counts"]["fact_competency_snapshots"] >= 5
    assert summary["vector_indexed_chunks"] > 0 and summary["silver_loaded_counts"]["employees"] == 5


def test_every_direct_read_entry_point_is_blocked(sealed):
    p = sealed["pipeline"]
    calls = [
        lambda: p.silver.get_dataframe("employees"),
        lambda: p.silver.query_table("employees"),
        lambda: p.silver.get_employee_bundle("EMP101"),
        lambda: p.olap.query_df("SELECT * FROM dim_employee"),
        lambda: p.olap.get_point_in_time_snapshots(SNAPSHOT_AS_OF),
        lambda: p.olap.get_fairness_parity_by_shift(),
        lambda: p.vector_store.search("resume contact"),
        lambda: p.oltp.get_plan_details("PLAN-EMP101"),
    ]
    for call in calls:
        with pytest.raises(DirectAccessDenied):
            call()


def test_blocked_direct_reads_are_audited_without_arguments(sealed):
    with pytest.raises(DirectAccessDenied):
        sealed["pipeline"].silver.query_table("employees", "employee_id = ?", ("EMP101",))
    events = SecureDataAccessService.from_pipeline(sealed["pipeline"]).audit.read_events()
    blocked = [e for e in events if e["event_type"] == "DIRECT_READ_BLOCKED"]
    assert blocked and blocked[-1]["details"] == {"store": "silver", "method": "query_table"}
    assert "EMP101" not in sealed["pipeline"].logs_dir.joinpath("member3_access_audit.jsonl").read_text()


def test_sanctioned_path_still_works_for_authorised_identities(sealed):
    svc = sealed["service"]
    assert svc.get_profile(Identity("EMPLOYEE", "EMP101"), "EMP101")["employee_id"] == "EMP101"
    assert svc.get_cohort_fairness(Identity("LD_PARTNER", "LD-1"))


def test_olap_snapshots_are_filtered_row_by_row(sealed):
    svc = sealed["service"]
    seen = lambda who: {r["employee_id"] for r in svc.get_point_in_time_snapshots(who, SNAPSHOT_AS_OF)}
    assert seen(Identity("EMPLOYEE", "EMP101")) == {"EMP101"}
    assert seen(Identity("MANAGER", "MGR-502")) == {"EMP102", "EMP202"} & seen(Identity("ADMIN", "A"))
    assert {"EMP101", "EMP102", "EMP103"} <= seen(Identity("ADMIN", "A")) == seen(Identity("LD_PARTNER", "LD-1"))
    assert seen(Identity("MANAGER", "MGR-999")) == set()  # no team: authorised role, nothing readable
    with pytest.raises(AccessDenied):
        svc.get_point_in_time_snapshots(Identity("SME_REVIEWER", "SME-01"), SNAPSHOT_AS_OF)
    with pytest.raises(AccessDenied):
        svc.get_point_in_time_snapshots(None, SNAPSHOT_AS_OF)


def test_cohort_aggregates_are_limited_to_ld_and_admin(sealed):
    svc = sealed["service"]
    for who in (Identity("EMPLOYEE", "EMP101"), Identity("MANAGER", "MGR-501"), Identity("SME_REVIEWER", "SME-01")):
        with pytest.raises(AccessDenied):
            svc.get_cohort_fairness(who)
    assert svc.get_cohort_fairness(Identity("ADMIN", "A"))


def test_vector_search_cannot_leak_other_employees_documents(sealed):
    svc = sealed["service"]
    # Unscoped search: catalogue documents only, and only for roles with catalogue access.
    hits = svc.search_documents(Identity("LD_PARTNER", "LD-1"), "resume mentor feedback onboarding", top_k=5)
    assert hits and all(not h["employee_id"] for h in hits)
    with pytest.raises(AccessDenied):
        svc.search_documents(Identity("EMPLOYEE", "EMP101"), "resume")
    # Scoped search: own documents + catalogue; another employee's documents are refused outright.
    own = svc.search_documents(Identity("EMPLOYEE", "EMP103"), "LangChain GCP Vertex AI PoC",
                               employee_id="EMP103", top_k=5)
    assert own and {h["employee_id"] for h in own} <= {None, "EMP103"}
    with pytest.raises(AccessDenied):
        svc.search_documents(Identity("EMPLOYEE", "EMP101"), "LangChain", employee_id="EMP103")
    with pytest.raises(AccessDenied):
        svc.search_documents(Identity("MANAGER", "MGR-501"), "LangChain", employee_id="EMP103")  # not their team
    assert svc.search_documents(Identity("MANAGER", "MGR-503"), "LangChain", employee_id="EMP103")


def test_oltp_plans_are_authorised_against_the_plans_employee(sealed):
    svc = sealed["service"]
    assert svc.get_plan(Identity("EMPLOYEE", "EMP101"), "PLAN-EMP101")["plan"]["employee_id"] == "EMP101"
    assert svc.get_plan(Identity("MANAGER", "MGR-501"), "PLAN-EMP101")
    for outsider in (Identity("EMPLOYEE", "EMP102"), Identity("MANAGER", "MGR-502"), Identity("SME_REVIEWER", "SME-01")):
        with pytest.raises(AccessDenied):
            svc.get_plan(outsider, "PLAN-EMP101")
    # No existence oracle: an unknown plan id is also a denial for roles that could not read it anyway.
    with pytest.raises(AccessDenied):
        svc.get_plan(Identity("EMPLOYEE", "EMP102"), "PLAN-DOES-NOT-EXIST")
    assert svc.get_plan(Identity("ADMIN", "A"), "PLAN-DOES-NOT-EXIST") is None


def test_trusted_context_does_not_leak_outside_its_block(sealed):
    with trusted_access():
        assert sealed["pipeline"].silver.query_table("employees")
    with pytest.raises(DirectAccessDenied):
        sealed["pipeline"].silver.query_table("employees")


def test_boundary_is_opt_in_so_existing_direct_callers_keep_working(shared_run):
    assert not shared_run["pipeline"].silver.get_dataframe("employees").empty  # default pipeline: not sealed


def test_constructing_the_service_seals_the_stores_it_wraps(fresh_run):
    p = fresh_run["pipeline"]
    assert not p.silver.get_dataframe("employees").empty
    SecureDataAccessService(p.silver, fresh_run["root"] / "a.jsonl")
    with pytest.raises(DirectAccessDenied):
        p.silver.get_dataframe("employees")


def test_no_application_module_reads_stores_directly():
    """Architectural guard: only storage internals and the sanctioned (trusted-path) services may read stores."""
    pattern = re.compile(
        r"\b(?:silver|olap|oltp|vector_store|vector)\.(?:get_dataframe|query_table|get_employee_bundle|query_df|"
        r"get_point_in_time_snapshots|get_fairness_parity_by_shift|search|get_plan_details)\(")
    allowed = {
        "data_ingestion/storage/olap_store.py", "data_ingestion/storage/vector_store.py",
        "data_ingestion/storage/silver_store.py",   # store internals
        "data_governance/secure_access.py", "data_governance/recovery.py",         # sanctioned, trusted path
        "data_governance/demo_member3_governance.py",                                                    # demonstrates the block itself
    }
    offenders = sorted(
        path.relative_to(SRC).as_posix() for path in SRC.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8")) and path.relative_to(SRC).as_posix() not in allowed
    )
    assert offenders == []


@pytest.fixture(scope="module")
def composed(tmp_path_factory):
    project = build_project(tmp_path_factory.mktemp("m3_composed"))
    app = build_secured_application(project)
    app.run(as_of=AS_OF)
    return app


def test_composition_root_runs_ingestion_with_every_store_sealed(composed):
    p = composed.pipeline
    for kind, store in (("silver", p.silver), ("olap", p.olap), ("vector", p.vector_store), ("oltp", p.oltp)):
        assert is_sealed(store, kind)
    with pytest.raises(DirectAccessDenied):
        p.silver.query_table("employees")
    assert composed.access.get_profile(Identity("ADMIN", "ADM-1"), "EMP101")["employee_id"] == "EMP101"


def test_listing_and_reconciliations_are_row_scoped_and_default_deny(composed):
    svc = composed.access
    assert {r["employee_id"] for r in svc.list_profiles(Identity("EMPLOYEE", "EMP101"))} == {"EMP101"}
    assert svc.list_profiles(Identity("MANAGER", "MGR-999")) == []
    assert "EMP104" not in {r["employee_id"] for r in svc.list_profiles(Identity("ADMIN", "ADM-1"))}
    assert svc.get_reconciliations(Identity("EMPLOYEE", "EMP101"), "EMP101")
    for who, subject in ((Identity("EMPLOYEE", "EMP102"), "EMP101"), (Identity("SME_REVIEWER", "SME-01"), "EMP101"),
                         (Identity("INTERN", "X"), "EMP101"), (None, "EMP101")):
        with pytest.raises(AccessDenied):
            svc.get_reconciliations(who, subject)
    for who in (Identity("SME_REVIEWER", "SME-01"), Identity("INTERN", "X"), None):
        with pytest.raises(AccessDenied):
            svc.list_profiles(who)


def test_unsealed_stores_are_rejected_by_the_composition_root(tmp_path, monkeypatch):
    monkeypatch.setattr("src.data_governance.composition.is_sealed", lambda store, kind: False)
    with pytest.raises(RuntimeError, match="Read boundary is not enforced"):
        build_secured_application(build_project(tmp_path))
