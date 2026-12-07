"""Cross-record contradictory feedback detection (Phase 2.4, test E)."""
import json

import pytest

from src.quality_governance import Member3QualityGate
from src.quality_governance.context import build_validation_context
from src.quality_governance.feedback_conflicts import detect_feedback_conflicts, write_review_queue

from tests.conftest import make_bronze


def interview(rec_id, emp, rating, notes="Solid candidate.", author="HIRING_MANAGER", **extra):
    return make_bronze("DS05", {
        "record_id": rec_id, "employee_id": emp, "feedback_type": "INTERVIEW", "author_role": author,
        "visibility_scope": "HR_RESTRICTED", "overall_rating": rating, "raw_notes": notes,
        "event_timestamp": "2026-11-12T15:00:00Z", **extra})


def appraisal(rec_id, emp, rating, comments="Meets expectations."):
    return make_bronze("DS07", {
        "record_id": rec_id, "employee_id": emp, "cycle_name": "FY26-H1", "appraisal_rating": rating,
        "reviewer_comments": comments, "event_timestamp": "2026-06-25T12:00:00Z"})


def peer360(rec_id, emp, rating, notes="Good collaborator.", author="PEER", **extra):
    return make_bronze("DS08", {
        "record_id": rec_id, "employee_id": emp, "feedback_type": "FEEDBACK_360", "author_role": author,
        "visibility_scope": "MANAGER_AND_LND", "overall_rating": rating, "raw_notes": notes,
        "event_timestamp": "2026-11-18T14:00:00Z", **extra})


def rules(conflicts, record_id):
    return {f.rule for f in conflicts.get(record_id, [])}


def test_high_rating_with_negative_recommendation_in_one_record():
    conflicts = detect_feedback_conflicts([interview("I1", "E1", 4.6, "Strong skills but do not hire.")])
    assert rules(conflicts, "I1") == {"RATING_VS_TEXT"}


def test_low_rating_with_strongly_positive_text():
    conflicts = detect_feedback_conflicts([appraisal("A1", "E1", 1.5, "Outstanding, ready for promotion.")])
    assert rules(conflicts, "A1") == {"RATING_VS_TEXT"}


def test_materially_different_reviewer_ratings_conflict_and_keep_provenance():
    records = [interview("I1", "E1", 4.8), appraisal("A1", "E1", 1.6)]
    conflicts = detect_feedback_conflicts(records)
    assert rules(conflicts, "I1") == rules(conflicts, "A1") == {"RATING_GAP"}
    finding = conflicts["I1"][0]
    assert finding.requires_human_review and finding.auto_resolution == "NONE"
    assert {(r["record_id"], r["source_id"], r["rating"]) for r in finding.records} == {
        ("I1", "DS05", 4.8), ("A1", "DS07", 1.6)}


def test_small_rating_difference_is_not_a_conflict():
    assert detect_feedback_conflicts([interview("I1", "E1", 4.2), appraisal("A1", "E1", 3.4)]) == {}


def test_same_reviewer_changing_over_time_is_not_a_conflict():
    records = [appraisal("A1", "E1", 4.8), appraisal("A2", "E1", 2.0)]
    assert detect_feedback_conflicts(records) == {}


def test_conflicting_competency_ratings_across_reviewers():
    records = [
        interview("I1", "E1", 3.5, competency_ratings={"Python": 5, "SQL": 3}),
        peer360("P1", "E1", 3.5, competency_ratings={"python": 2, "SQL": 3}),
    ]
    conflicts = detect_feedback_conflicts(records)
    assert rules(conflicts, "I1") == rules(conflicts, "P1") == {"COMPETENCY_GAP"}


def test_contradictory_appraisal_and_interview_recommendations():
    records = [interview("I1", "E1", 3.0, "Strongly recommend for the role."),
               peer360("P1", "E1", 3.0, "Not recommended, reject.")]
    assert rules(detect_feedback_conflicts(records), "P1") == {"RECOMMENDATION_CLASH"}


def test_conflicts_are_scoped_per_employee():
    records = [interview("I1", "E1", 4.9), appraisal("A2", "E2", 1.0)]
    assert detect_feedback_conflicts(records) == {}


def test_gate_flags_conflict_for_human_review_without_rejecting_or_choosing(tmp_path):
    records = [interview("I1", "E1", 4.8), appraisal("A1", "E1", 1.6)]
    ctx = build_validation_context(records)
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    decisions = [gate.validate_and_scrub(r, ctx) for r in records]
    for decision in decisions:
        assert decision.status == "WARN"  # accepted with a review flag; employee/records not rejected
        assert "REVIEW_REQUIRED:FEEDBACK_CONFLICT:RATING_GAP" in decision.violations
    # Neither reviewer's rating was altered or dropped.
    assert [d.scrubbed_payload.get("overall_rating", d.scrubbed_payload.get("appraisal_rating"))
            for d in decisions] == [4.8, 1.6]


def test_review_queue_is_privacy_safe_and_traceable(tmp_path):
    records = [interview("I1", "E1", 4.8, "Reach me at person@example.com"), appraisal("A1", "E1", 1.6)]
    queue = tmp_path / "queue.jsonl"
    count = write_review_queue(queue, detect_feedback_conflicts(records), "RUN-1", "v2.0.0")
    assert count == 1
    text = queue.read_text()
    assert "person@example.com" not in text and "raw_notes" not in text
    item = json.loads(text.splitlines()[0])
    assert item["status"] == "PENDING_HUMAN_REVIEW" and item["run_id"] == "RUN-1"
    assert {r["record_id"] for r in item["records"]} == {"I1", "A1"}


def test_explicit_existing_contradiction_still_quarantines_record(tmp_path):
    record = interview("I1", "E1", 4.9, "CONTRADICTION: Rating 4.9 conflicts with DO_NOT_HIRE")
    result = Member3QualityGate(tmp_path / "a.jsonl").validate_and_scrub(record, build_validation_context([record]))
    assert result.status == "QUARANTINE" and "CONTRADICTORY_HR_FEEDBACK" in result.violations


@pytest.mark.parametrize("notes", ["Not recommended for promotion", "do not recommend", "Reject"])
def test_negation_is_not_treated_as_positive(notes):
    conflicts = detect_feedback_conflicts([interview("I1", "E1", 2.0, notes)])
    assert conflicts == {}


# ---- hardening: every unresolved conflict becomes an explicit, provenance-carrying human-review item ------
from src.quality_governance.feedback_conflicts import REVIEW_DECISIONS, ReviewQueue  # noqa: E402
from src.quality_governance.readiness import evaluate_employee_readiness  # noqa: E402
from src.quality_governance.secure_access import AccessDenied, Identity  # noqa: E402


def test_explicit_contradiction_without_any_second_record_is_still_queued_for_review():
    record = interview("I1", "E1", 3.0, "CONTRADICTION: notes disagree with the scorecard")
    conflicts = detect_feedback_conflicts([record])
    assert rules(conflicts, "I1") == {"EXPLICIT_CONTRADICTION"}  # the gate quarantines it; a human must still see it


def test_queue_items_carry_source_provenance_and_no_free_text(tmp_path):
    records = [interview("I1", "E1", 4.8, "do not hire, call 9876543210"), appraisal("A1", "E1", 1.6)]
    queue = ReviewQueue(tmp_path / "q.jsonl")
    assert queue.enqueue(detect_feedback_conflicts(records), "RUN-1", "v2.0.0") == 2  # RATING_VS_TEXT + RATING_GAP
    text = (tmp_path / "q.jsonl").read_text()
    assert "9876543210" not in text and "do not hire" not in text
    item = next(i for i in queue.items() if i["rule"] == "RATING_GAP")
    assert item["decision_required"] and item["allowed_decisions"] == list(REVIEW_DECISIONS)
    for source in item["records"]:
        assert {"record_id", "source_id", "bronze_record_id", "original_source_ref", "payload_hash_sha256",
                "author_role", "rating"} <= set(source)
    assert {s["bronze_record_id"] for s in item["records"]} == {r.bronze_record_id for r in records}
    assert item["review_id"].startswith("REV-") and item["status"] == "PENDING_HUMAN_REVIEW"


def test_enqueue_is_idempotent_and_reopens_only_when_the_evidence_changes(tmp_path):
    queue = ReviewQueue(tmp_path / "q.jsonl")
    records = [interview("I1", "E1", 4.8), appraisal("A1", "E1", 1.6)]
    assert queue.enqueue(detect_feedback_conflicts(records), "RUN-1", "v") == 1
    assert queue.enqueue(detect_feedback_conflicts(records), "RUN-2", "v") == 0  # re-running does not duplicate
    changed = [interview("I1", "E1", 4.9), appraisal("A1", "E1", 1.6)]
    for r in changed:
        object.__setattr__(r, "payload_hash_sha256", "changed-" + r.record_id)
    assert queue.enqueue(detect_feedback_conflicts(changed), "RUN-3", "v") == 1  # same review_id, new evidence
    assert len({i["review_id"] for i in queue.items()}) == 1 and len(queue.pending()) == 2


ADMIN = Identity("ADMIN", "ADM-1")


def test_only_authorised_humans_can_record_a_decision_and_evidence_is_never_altered(tmp_path):
    records = [interview("I1", "E1", 4.8), appraisal("A1", "E1", 1.6)]
    queue = ReviewQueue(tmp_path / "q.jsonl")
    queue.enqueue(detect_feedback_conflicts(records), "RUN-1", "v")
    review_id = queue.pending()[0]["review_id"]
    for outsider in (Identity("MANAGER", "MGR-1"), Identity("LD_PARTNER", "LD-1"), Identity("EMPLOYEE", "E1"), None):
        with pytest.raises(AccessDenied):
            queue.decide(outsider, review_id, "ESCALATE_TO_HR", "r")
    with pytest.raises(ValueError):
        queue.decide(ADMIN, review_id, "AUTO_APPROVE", "r")
    with pytest.raises(ValueError):
        queue.decide(ADMIN, review_id, "ESCALATE_TO_HR", "  ")
    with pytest.raises(LookupError):
        queue.decide(ADMIN, "REV-unknown", "ESCALATE_TO_HR", "r")
    entry = queue.decide(ADMIN, review_id, "ESCALATE_TO_HR", "Ratings differ; asked HR to interview reviewers (hr@example.com)")
    assert entry["decision"] == "ESCALATE_TO_HR" and "hr@example.com" not in json.dumps(entry)
    assert queue.pending() == [] and queue.items()[0]["status"] == "DECIDED"
    with pytest.raises(LookupError):
        queue.decide(ADMIN, review_id, "RECONCILED_NO_ACTION", "second attempt")  # already decided


def test_pending_review_is_visible_to_downstream_but_never_auto_rejects_the_employee(tmp_path):
    records = [interview("I1", "E1", 4.8), appraisal("A1", "E1", 1.6)]
    queue = ReviewQueue(tmp_path / "q.jsonl")
    queue.enqueue(detect_feedback_conflicts(records), "RUN-1", "v")
    completeness = {"overall_status": "READY", "blocking_sources": [], "degraded_sources": [],
                    "sources": {"DS20": {"status": "PRESENT", "required": True}}}
    sched = [{"employee_id": "E1", "weekly_available_hours": 6.0}]
    ready = evaluate_employee_readiness("E1", quarantined_employee_ids=set(), completeness_report=completeness,
                                        schedule_records=sched, pending_review_employee_ids=queue.pending_employee_ids())
    assert ready["ready"] and ready["status"] == "READY_WITH_FLAGS"
    assert "HUMAN_REVIEW_PENDING:FEEDBACK_CONFLICT" in ready["flags"]


def test_pipeline_queues_every_record_that_the_gate_flagged_as_conflicting(shared_run):
    events = [json.loads(line) for line in
              (shared_run["root"] / "logs" / "member3_quality_gate.jsonl").read_text().splitlines()]
    flagged = {e["record_id"] for e in events
               if e["ingestion_run_id"] == shared_run["summary"]["run_id"] and any(
                   v == "CONTRADICTORY_HR_FEEDBACK" or v.startswith("REVIEW_REQUIRED:FEEDBACK_CONFLICT")
                   for v in e["violations"])}
    queue = ReviewQueue(shared_run["root"] / "logs" / "human_review_queue.jsonl")
    queued = {s["record_id"] for item in queue.pending() for s in item["records"]}
    assert flagged and flagged <= queued  # nothing flagged escapes human review, incl. quarantined records
    assert {"FB-INT-EMP104", "APR-EMP104-2026H1"} <= queued
    assert all(i["decision_required"] and i["auto_resolution"] == "NONE" for i in queue.pending())
