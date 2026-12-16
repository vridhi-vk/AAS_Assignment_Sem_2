"""
Source-feed completeness reporting.

``assess_source_completeness`` is the original (backward-compatible) primitive.
``evaluate_source_completeness`` adds freshness (STALE), overall readiness and the safe-behaviour
policy that the ingestion pipeline, the quality gate and downstream members consume.

Safe-behaviour policy
---------------------
* Mandatory feed NOT_REGISTERED / INGESTION_FAILED / EMPTY  -> overall BLOCKED.
  Downstream consumers must call ``assert_downstream_ready`` and must not generate
  recommendations or schedules from the affected data.
* Mandatory feed STALE                                       -> overall DEGRADED (usable, flagged).
* Optional feed problem                                      -> DEGRADED with the documented fallback
  policy for that feed (never silently treated as "zero" or "unrestricted").
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional


def assess_source_completeness(expected_sources, registered_sources, received_counts, failed_sources=()):
    registered, failed = set(registered_sources), set(failed_sources)
    report = {}
    for source_id, expectation in expected_sources.items():
        count = int(received_counts.get(source_id, 0))
        required = bool(expectation.get("required", False))
        if source_id not in registered:
            status = "NOT_REGISTERED"
        elif source_id in failed:
            status = "INGESTION_FAILED"
        elif count == 0:
            status = "EMPTY"
        else:
            status = "PRESENT"
        report[source_id] = {
            "source_id": source_id, "status": status, "required": required,
            "cadence": expectation.get("cadence", "UNSPECIFIED"),
            "received_records": count, "action_required": required and status != "PRESENT",
        }
    return report


# Expected-source registration: mandatory vs optional, cadence and freshness window.
# max_age_days is measured against the newest event_timestamp seen in the feed.
DEFAULT_SOURCE_EXPECTATIONS: dict[str, dict[str, Any]] = {
    "DS01": {"name": "Employee profile feed", "required": True, "cadence": "BATCH", "max_age_days": 45,
             "fallback": "NONE: employee journeys cannot be generated without the profile feed"},
    "DS03": {"name": "JD / competency feed", "required": True, "cadence": "BATCH", "max_age_days": 400,
             "fallback": "NONE: JD version validation requires the JD catalogue"},
    "DS04": {"name": "Competency matrix", "required": True, "cadence": "BATCH", "max_age_days": 400,
             "fallback": "NONE: gap analysis requires competency requirements"},
    "DS13": {"name": "Learning module catalogue", "required": True, "cadence": "BATCH", "max_age_days": 200,
             "fallback": "NONE: plans cannot reference unknown modules"},
    "DS14": {"name": "Module prerequisites", "required": True, "cadence": "BATCH", "max_age_days": 200,
             "fallback": "NONE: without prerequisites a plan order cannot be proven (MB09)"},
    "DS15": {"name": "Evaluation rubric catalogue", "required": True, "cadence": "BATCH", "max_age_days": 200,
             "fallback": "NONE: evaluation criteria cannot be produced without approved rubrics"},
    "DS18": {"name": "HRMS leave feed", "required": True, "cadence": "EVENT_DRIVEN", "max_age_days": 45,
             "fallback": "NONE: missing leave data is NOT treated as zero leave"},
    "DS19": {"name": "HRMS shift feed", "required": True, "cadence": "BATCH", "max_age_days": 45,
             "fallback": "NONE: missing shift data is NOT treated as an unrestricted schedule"},
    "DS20": {"name": "Calendar availability feed", "required": True, "cadence": "ON_DEMAND", "max_age_days": 45,
             "fallback": "NONE: baseline capacity is required for scheduling"},
    "DS21": {"name": "Sprint/release calendar", "required": False, "cadence": "EVENT_DRIVEN", "max_age_days": 90,
             "fallback": "PROCEED_FLAGGED: schedules use baseline capacity and are flagged as workload-unaware"},
    "DS22": {"name": "PoC milestones", "required": False, "cadence": "EVENT_DRIVEN", "max_age_days": 90,
             "fallback": "PROCEED_FLAGGED: PoC deadlines unavailable; plans flagged"},
    "DS23": {"name": "Work-schedule change events", "required": False, "cadence": "EVENT_DRIVEN", "max_age_days": 90,
             "fallback": "PROCEED_FLAGGED: schedule changes unavailable; plans flagged"},
    "DS05": {"name": "Interview feedback", "required": False, "cadence": "ON_DEMAND", "max_age_days": 730,
             "fallback": "PROCEED_FLAGGED: no interview evidence is assumed"},
    "DS07": {"name": "Performance appraisals", "required": False, "cadence": "BATCH", "max_age_days": 400,
             "fallback": "PROCEED_FLAGGED: promotion evidence unavailable"},
    "DS16": {"name": "SME reviewer directory", "required": False, "cadence": "BATCH", "max_age_days": 400,
             "fallback": "PROCEED_FLAGGED: reviewer assignment deferred to human"},
}

SCHEDULE_FEEDS = ("DS18", "DS19", "DS20")


class SourceCompletenessError(RuntimeError):
    """Raised when downstream processing is attempted while mandatory feeds are unavailable."""


def load_source_expectations(path: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """Load expectations from JSON (schemas/source_expectations.json) or fall back to defaults."""
    if path and Path(path).exists():
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data.get("sources", data)
    return {k: dict(v) for k, v in DEFAULT_SOURCE_EXPECTATIONS.items()}


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def evaluate_source_completeness(
    expectations: Mapping[str, Mapping[str, Any]],
    registered_sources: Iterable[str],
    received_counts: Mapping[str, int],
    failed_sources: Iterable[str] = (),
    latest_event_timestamps: Optional[Mapping[str, Optional[str]]] = None,
    as_of: Optional[datetime] = None,
) -> dict[str, Any]:
    """Source-level completeness + freshness report with an overall downstream readiness status."""
    as_of = as_of or datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    latest = latest_event_timestamps or {}
    base = assess_source_completeness(expectations, registered_sources, received_counts, failed_sources)

    sources: dict[str, dict[str, Any]] = {}
    blocking: list[str] = []
    degraded: list[str] = []
    for source_id, item in base.items():
        expectation = expectations[source_id]
        status = item["status"]
        age_days: Optional[int] = None
        newest = _parse_ts(latest.get(source_id))
        if status == "PRESENT" and newest is not None:
            age_days = max((as_of - newest).days, 0)
            max_age = expectation.get("max_age_days")
            if max_age is not None and age_days > int(max_age):
                status = "STALE"
        required = item["required"]
        if required and status in {"NOT_REGISTERED", "INGESTION_FAILED", "EMPTY"}:
            blocking.append(source_id)
        elif status != "PRESENT":
            degraded.append(source_id)
        sources[source_id] = {
            **item, "status": status, "name": expectation.get("name", source_id),
            "max_age_days": expectation.get("max_age_days"), "age_days": age_days,
            "latest_event_timestamp": latest.get(source_id),
            "action_required": required and status != "PRESENT",
            "fallback_policy": expectation.get("fallback", "UNSPECIFIED"),
        }
    overall = "BLOCKED" if blocking else ("DEGRADED" if degraded else "READY")
    return {
        "overall_status": overall,
        "downstream_ready": overall != "BLOCKED",
        "as_of": as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "blocking_sources": sorted(blocking),
        "degraded_sources": sorted(degraded),
        "sources": sources,
    }


def assert_downstream_ready(report: Optional[Mapping[str, Any]], allow_degraded: bool = True) -> None:
    """Gate for Member 4/5: refuse to proceed when mandatory feeds are unavailable."""
    if not report:
        raise SourceCompletenessError("Source completeness status unavailable; refusing downstream processing.")
    if report.get("overall_status") == "BLOCKED":
        raise SourceCompletenessError(
            "Mandatory source feeds unavailable: " + ", ".join(report.get("blocking_sources", []))
        )
    if not allow_degraded and report.get("overall_status") == "DEGRADED":
        raise SourceCompletenessError(
            "Degraded source feeds: " + ", ".join(report.get("degraded_sources", []))
        )


def unavailable_mandatory_feeds(report: Optional[Mapping[str, Any]], feeds: Iterable[str]) -> list[str]:
    """Which of ``feeds`` are mandatory and not available at all (STALE counts as available-but-flagged)."""
    if not report:
        return []
    out = []
    for feed in feeds:
        item = report.get("sources", {}).get(feed)
        if item and item.get("required") and item.get("status") in {"NOT_REGISTERED", "INGESTION_FAILED", "EMPTY"}:
            out.append(feed)
    return out
