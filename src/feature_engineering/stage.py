"""
Member 4 stage functions: what the end-to-end flow (``src/run_pipeline.py``) and the Member 4 demo both call.

Each function takes the objects produced by the earlier stages (a ``SecuredApplication`` and its ingestion summary)
and returns JSON-safe results. No function here reads a store directly; all input goes through
``GovernedFeatureDataReader`` -> ``SecureDataAccessService``.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from src.data_governance.composition import SecuredApplication
from src.data_ingestion.utils.audit_logger import StructuredAuditLogger

from .common import FEATURE_VERSION, format_utc_iso, parse_iso_date, parse_utc_timestamp
from .reader import FEATURE_PIPELINE_IDENTITY, GovernedFeatureDataReader
from .service import Member4FeatureService
from .store import UnifiedFeatureStore

def build_feature_service(
    app: SecuredApplication,
    ingestion_summary: Mapping[str, Any],
    project_root: Path,
    *,
    dataset_version: str = "v2.0.0",
) -> Member4FeatureService:
    """Wire reader (governed) + feature store + audit log into the service."""
    audit = StructuredAuditLogger(
        Path(project_root) / "logs" / "member4_feature_pipeline.jsonl",
        run_id=ingestion_summary["run_id"],
        dataset_version=dataset_version,
    )
    reader = GovernedFeatureDataReader.from_secured_app(app, summary=ingestion_summary, dataset_version=dataset_version)
    store = UnifiedFeatureStore(Path(project_root) / "storage" / "feature_store")
    return Member4FeatureService(reader=reader, store=store, audit_logger=audit)


def select_batch_targets(service: Member4FeatureService) -> List[str]:
    """Employees to attempt: every live (non-historical) employee Silver holds, plus every quarantined id.

    Quarantined ids are attempted on purpose: the point is to prove the block (nothing is written for them).
    """
    visible = service.reader.list_eligible_employee_ids(FEATURE_PIPELINE_IDENTITY)
    return sorted(set(visible) | set(service.reader.quarantined_employee_ids))


def materialize_and_audit(
    service: Member4FeatureService,
    *,
    as_of_timestamp: str,
    dataset_version: str = "v2.0.0",
    employee_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Batch-materialise offline + online features, then run the three safeguard audits."""
    identity = FEATURE_PIPELINE_IDENTITY
    targets = list(employee_ids) if employee_ids is not None else select_batch_targets(service)
    batch = service.materialize_batch_offline(
        identity=identity,
        as_of_timestamp=as_of_timestamp,
        dataset_version=dataset_version,
        employee_ids=targets,
        also_sync_online=True,
    )
    served = sorted(batch["materialized"].keys())
    parity = service.audit_offline_online_parity(employee_ids=served, identity=identity, as_of_timestamp=as_of_timestamp)
    leakage = service.audit_temporal_leakage_prevention(identity=identity)
    fairness = service.audit_counterfactual_fairness(employee_ids=served, identity=identity, as_of_timestamp=as_of_timestamp)
    return {
        "attempted_employee_ids": sorted(targets),
        "materialized": batch["materialized"],           # FeatureRecord objects (callers serialise)
        "blocked": batch["blocked"],
        "audits": {
            "offline_online_parity": parity,
            "temporal_leakage_prevention": leakage,
            "counterfactual_fairness": fairness,
        },
    }


def refresh_for_schedule_events(
    service: Member4FeatureService,
    *,
    as_of_timestamp: str,
    dataset_version: str = "v2.0.0",
    employee_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Process the DS23 work-schedule change events that are still relevant at the flow's as-of.

    The events are READ FROM THE DATA (governed schedule reads), not hard-coded. Each event is evaluated when it takes
    effect: refresh as-of = max(flow as-of, event start date at the flow's time of day, time the event was received).
    The event's own effect is measured against the same as-of without the event (see
    ``Member4FeatureService.refresh_on_schedule_event``). Afterwards the baseline online vector is restored, so the
    online store keeps serving the flow's as-of.
    """
    identity = FEATURE_PIPELINE_IDENTITY
    flow_as_of = parse_utc_timestamp(as_of_timestamp)
    assert flow_as_of is not None
    targets = list(employee_ids) if employee_ids is not None else service.reader.list_eligible_employee_ids(identity)
    processed: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for eid in sorted(targets):
        events = service.reader.list_schedule_change_events(identity, eid)
        for event in events:
            event_id = str(event.get("schedule_event_id") or event.get("record_id"))
            start, end = parse_iso_date(event.get("start_date")), parse_iso_date(event.get("end_date"))
            received = parse_utc_timestamp(event.get("event_timestamp"))
            if start is None or end is None or received is None:
                skipped.append({"employee_id": eid, "event_id": event_id, "reason": "INVALID_EVENT_DATES"})
                continue
            if end < flow_as_of.date():
                skipped.append({"employee_id": eid, "event_id": event_id, "reason": "EVENT_ENDED_BEFORE_AS_OF"})
                continue
            takes_effect = datetime.combine(start, flow_as_of.timetz())
            refresh_as_of = format_utc_iso(max(flow_as_of, takes_effect, received))
            _, diff = service.refresh_on_schedule_event(
                employee_id=eid, schedule_event=event, identity=identity,
                as_of_timestamp=refresh_as_of, dataset_version=dataset_version,
            )
            processed.append(diff)
        if events:
            service.serve_online(employee_id=eid, identity=identity, as_of_timestamp=as_of_timestamp,
                                 dataset_version=dataset_version, recompute=True)
    primary = processed[0] if processed else {}
    return {**primary, "events_processed": len(processed), "events": processed, "skipped_events": skipped}


def build_report(
    service: Member4FeatureService,
    ingestion_summary: Mapping[str, Any],
    *,
    as_of_timestamp: str,
    dataset_version: str,
    materialization: Mapping[str, Any],
    schedule_refresh: Mapping[str, Any],
) -> Dict[str, Any]:
    store = service.store
    return {
        "run_id": ingestion_summary["run_id"],
        "dataset_version": dataset_version,
        "feature_version": FEATURE_VERSION,
        "transformation_hash": service.transformer.transformation_hash,
        "as_of_timestamp": as_of_timestamp,
        "materialized_features": {eid: rec.to_dict() for eid, rec in materialization["materialized"].items()},
        "blocked_employees": materialization["blocked"],
        "audits": materialization["audits"],
        "event_driven_schedule_refresh_demo": dict(schedule_refresh),
        "offline_training_rows": len(store.get_training_dataframe("2099-12-31T23:59:59Z")),
        "online_served_employees": store.list_online_employee_ids(),
    }
