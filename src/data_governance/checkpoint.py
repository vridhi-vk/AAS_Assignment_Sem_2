"""
Governance checkpoint: the Member 3 stage of the end-to-end flow.

Runs after ingestion (where the quality gate already decided PASS / WARN / QUARANTINE per record) and before any
feature is computed. It answers three questions with evidence from THIS run, not from configuration:

  1. Is the read boundary actually sealed on every store, and does it actually deny direct reads and
     unauthorised roles right now? (live probes, each one audited by ``SecureDataAccessService``)
  2. Are the mandatory sources complete enough for downstream consumers (``downstream_ready``)?
  3. Which employees may drive recommendations (readiness) and which are quarantined / not ready, and why?

``build_readiness_context`` is also the single place that turns a run into the inputs of
``evaluate_employee_readiness``; downstream stages (Member 4) reuse it instead of re-deriving it.
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Set

from src.data_governance.composition import SecuredApplication
from src.data_governance.feedback_conflicts import ReviewQueue
from src.data_governance.read_boundary import is_sealed, probe_read_blocked
from src.data_governance.readiness import evaluate_employee_readiness
from src.data_governance.secure_access import AccessDenied, Identity

GOVERNANCE_IDENTITY = Identity(role="ADMIN", actor_id="GOVERNANCE_CHECKPOINT")

# Shared catalogues every plan depends on. One quarantined row silently changes plans for everyone (e.g. a lost DS14
# prerequisite edge reorders modules), so any quarantined catalogue record fails the checkpoint.
CATALOGUE_SOURCES = ("DS03", "DS04", "DS13", "DS14", "DS15")


def build_readiness_context(
    app: SecuredApplication,
    summary: Optional[Mapping[str, Any]] = None,
    dataset_version: str = "v2.0.0",
) -> Dict[str, Any]:
    """Inputs for ``evaluate_employee_readiness``: quarantined ids, source completeness, pending human reviews.

    Quarantine is read for the run described by ``summary`` (or the latest run summary on disk): every run re-evaluates
    every record, so an employee quarantined in an older run but clean in this one is not blocked. Only employee ids
    are taken from quarantine; quarantined payloads are never copied out of the quarantine store.
    """
    summary_path = app.pipeline.logs_dir / "latest_run_summary.json"
    source: Mapping[str, Any] = summary or (
        json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    )
    run_id = source.get("run_id")
    quarantined: Set[str] = {
        str(q["employee_id"])
        for q in app.pipeline.quarantine.read_all(dataset_version=dataset_version, run_id=run_id)
        if q.get("employee_id")
    }
    completeness = source.get("source_completeness")

    # Persistent queue: an item stays pending until a human decision is recorded (ReviewQueue joins the decisions).
    queue = ReviewQueue(app.pipeline.logs_dir / "human_review_queue.jsonl")
    pending: Set[str] = {str(e) for e in queue.pending_employee_ids() if e}
    return {
        "quarantined_employee_ids": quarantined,
        "completeness_report": completeness,
        "pending_review_employee_ids": pending,
    }


def _probe(name: str, expected_exception: type, action) -> Dict[str, Any]:
    """Run an action that MUST be refused; record whether it was."""
    try:
        action()
    except expected_exception:
        return {"probe": name, "denied": True}
    except Exception as exc:  # refused for the wrong reason still counts as a failed probe
        return {"probe": name, "denied": False, "error": type(exc).__name__}
    return {"probe": name, "denied": False}


def _probe_withheld(name: str, action, forbidden_sources: Set[str]) -> Dict[str, Any]:
    """Run a read that is allowed but must not return rows from ``forbidden_sources``."""
    try:
        rows = action()
    except AccessDenied:
        return {"probe": name, "denied": True}
    leaked = sorted({str(r.get("source_id")) for r in rows} & forbidden_sources)
    return {"probe": name, "denied": not leaked, **({"leaked_sources": leaked} if leaked else {})}


def run_governance_checkpoint(
    app: SecuredApplication,
    summary: Mapping[str, Any],
    *,
    dataset_version: str = "v2.0.0",
    identity: Identity = GOVERNANCE_IDENTITY,
) -> Dict[str, Any]:
    pipeline = app.pipeline
    stores = {"silver": pipeline.silver, "olap": pipeline.olap, "vector": pipeline.vector_store, "oltp": pipeline.oltp}
    sealed = {kind: is_sealed(store, kind) for kind, store in stores.items()}

    context = build_readiness_context(app, summary, dataset_version)
    completeness = context["completeness_report"] or {}

    # Live probes: the boundary must refuse these right now.
    probes: List[Dict[str, Any]] = [
        *({"probe": f"direct_{kind}_read_blocked", "denied": probe_read_blocked(store, kind)}
          for kind, store in stores.items()),
        _probe("employee_cannot_read_peer_profile", AccessDenied,
               lambda: app.access.get_profile(Identity("EMPLOYEE", "EMP101"), "EMP102")),
        _probe("ld_partner_cannot_read_interview_notes", AccessDenied,
               lambda: app.access.get_interview_notes(Identity("LD_PARTNER", "LD-PROBE"), "EMP101")),
        _probe("missing_identity_denied", AccessDenied, lambda: app.access.get_profile(None, "EMP101")),
    ]
    # Promotion-committee inputs (mentor assessments, promotion-readiness notes) and resumes reachable through
    # document search / reconciliations must follow the same role rules as promotion_data.
    restricted = {"DS10", "DS26"}
    live_ids = sorted(str(p["employee_id"]) for p in app.access.list_profiles(identity)
                      if str(p.get("scenario_type", "")).upper() != "HISTORICAL")
    for eid in live_ids:
        probes.append(_probe_withheld(
            f"ld_partner_search_withholds_promotion_notes_{eid}",
            lambda e=eid: app.access.search_documents(Identity("LD_PARTNER", "LD-PROBE"), "promotion mentor notes",
                                                      employee_id=e, top_k=10), restricted | {"DS02"}))
        probes.append(_probe_withheld(
            f"employee_reconciliations_withhold_promotion_notes_{eid}",
            lambda e=eid: app.access.get_reconciliations(Identity("EMPLOYEE", e), e), restricted))

    catalogue_quarantine: Dict[str, int] = dict(Counter(
        str(q["source_id"]) for q in pipeline.quarantine.read_all(
            dataset_version=dataset_version, run_id=summary.get("run_id"))
        if q.get("source_id") in CATALOGUE_SOURCES))

    readiness: Dict[str, Dict[str, Any]] = {}
    for profile in app.access.list_profiles(identity):
        if str(profile.get("scenario_type", "")).upper() == "HISTORICAL":
            continue  # historical cohort has no live schedule feed by design; not a delivery target
        eid = str(profile["employee_id"])
        readiness[eid] = evaluate_employee_readiness(
            eid,
            quarantined_employee_ids=context["quarantined_employee_ids"],
            completeness_report=completeness,
            schedule_records=app.access.get_schedule(identity, eid),
            schedule_feed="DS20",
            pending_review_employee_ids=context["pending_review_employee_ids"],
        )
    for eid in sorted(context["quarantined_employee_ids"]):
        readiness.setdefault(eid, evaluate_employee_readiness(
            eid, quarantined_employee_ids=context["quarantined_employee_ids"], completeness_report=completeness,
            schedule_records=[], pending_review_employee_ids=context["pending_review_employee_ids"]))

    reason_counts = Counter(r for item in readiness.values() for r in item["reasons"])
    all_sealed = all(sealed.values())
    probes_ok = all(p["denied"] for p in probes)
    downstream_ready = bool(completeness.get("downstream_ready"))
    catalogue_ok = not catalogue_quarantine
    return {
        "passed": all_sealed and probes_ok and downstream_ready and catalogue_ok,
        "read_boundary_sealed": sealed,
        "catalogue_quarantined_records": catalogue_quarantine,
        "rbac_probes": probes,
        "source_completeness": {
            "overall_status": completeness.get("overall_status"),
            "downstream_ready": downstream_ready,
            "blocking_sources": completeness.get("blocking_sources", []),
            "degraded_sources": completeness.get("degraded_sources", []),
        },
        "quarantined_employee_ids": sorted(context["quarantined_employee_ids"]),
        "pending_human_review_employee_ids": sorted(context["pending_review_employee_ids"]),
        "ready_employee_ids": sorted(e for e, r in readiness.items() if r["ready"]),
        "not_ready": {e: r["reasons"] for e, r in sorted(readiness.items()) if not r["ready"]},
        "not_ready_reason_counts": dict(reason_counts),
        "gate_counts": {
            "quarantined_records": summary.get("quarantined_records_count"),
            "human_review_items": summary.get("human_review_items_count"),
            "dlq_events": summary.get("dlq_events_count"),
        },
    }
