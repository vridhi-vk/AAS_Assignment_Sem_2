from __future__ import annotations

from .common import FORBIDDEN_LEAKAGE_FIELDS, LeakageViolationError, format_utc_iso, parse_iso_date, parse_utc_timestamp

from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union



from src.data_ingestion.utils.audit_logger import StructuredAuditLogger


# =============================================================================
# 4. POINT-IN-TIME (PIT) DATA LEAKAGE GUARD
# =============================================================================

class PointInTimeLeakageGuard:
    """
    Enforces strict temporal Point-in-Time (PIT) correctness and post-outcome
    target exclusion before any record enters feature engineering.

    Safeguards:
      1. Temporal cutoff: Keeps only records where `event_timestamp <= as_of`
         AND (if present) `available_at <= as_of` AND `assessed_at <= as_of`
         AND `completed_date <= as_of.date()`.
      2. Post-outcome stripping: Removes `FORBIDDEN_LEAKAGE_FIELDS` (e.g.,
         `post_score`, `passed`, `skill_lift_delta`, `promotion_nominated`)
         before passing payloads to feature calculators.
      3. Strict mode option: Can either filter safely (standard PIT batch/online
         extraction) or raise `LeakageViolationError` when an upstream caller
         explicitly injects future/post-outcome fields into a sealed feature call.
    """

    def __init__(self, audit_logger: Optional[StructuredAuditLogger] = None) -> None:
        self.audit = audit_logger

    def filter_pit_records(
        self,
        records: Sequence[Mapping[str, Any]],
        as_of_timestamp: Union[str, datetime],
        *,
        # NB: ingestion/processing times (ingestion_timestamp, reconciled_at) are NOT effective times: they are the
        # pipeline wall clock, so using them as a cutoff makes features depend on the day the pipeline ran.
        timestamp_fields: Sequence[str] = ("event_timestamp", "available_at", "assessed_at"),
        date_fields: Sequence[str] = ("completed_date",),
        strip_forbidden_fields: bool = True,
        raise_on_future: bool = False,
        source_label: str = "unknown",
        require_timestamp: bool = False,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
        """
        Filter records strictly to `ts <= as_of` and strip forbidden post-outcome keys.

        ``require_timestamp=True`` makes the guard fail closed for temporal feeds: a row that carries none of the
        ``timestamp_fields`` / ``date_fields`` cannot be proven to exist at the cut-off, so it is excluded (or, in
        strict mode, rejected) instead of silently kept.
        """
        cutoff = parse_utc_timestamp(as_of_timestamp)
        if cutoff is None:
            raise ValueError(f"Invalid as_of_timestamp: {as_of_timestamp!r}")

        eligible: List[Dict[str, Any]] = []
        stats = {"received": len(records), "kept": 0, "excluded_future": 0, "excluded_undated": 0,
                 "stripped_leakage_keys": 0}

        for row in records:
            if require_timestamp and not _has_effective_time(row, timestamp_fields, date_fields):
                stats["excluded_undated"] += 1
                if self.audit:
                    self.audit.log(
                        stage="LEAKAGE_GUARD",
                        event_type="UNDATED_RECORD_EXCLUDED",
                        status="BLOCKED_LEAKAGE",
                        source_type=source_label,
                        record_id=str(row.get("record_id") or row.get("schedule_event_id") or ""),
                        details={"reason": "no effective time on a temporal record"},
                    )
                if raise_on_future:
                    raise LeakageViolationError(
                        f"Point-in-time leakage violation in {source_label}: record has no effective time"
                    )
                continue
            is_future = False
            future_reason = ""
            for field_name in timestamp_fields:
                raw_ts = row.get(field_name)
                if raw_ts is not None and str(raw_ts).strip():
                    parsed_ts = parse_utc_timestamp(raw_ts)
                    if parsed_ts is not None and parsed_ts > cutoff:
                        is_future = True
                        future_reason = f"{field_name}={raw_ts} > as_of={format_utc_iso(cutoff)}"
                        break
            if not is_future:
                for df_name in date_fields:
                    raw_d = row.get(df_name)
                    if raw_d is not None and str(raw_d).strip():
                        parsed_d = parse_iso_date(raw_d)
                        if parsed_d is not None and parsed_d > cutoff.date():
                            is_future = True
                            future_reason = f"{df_name}={raw_d} > as_of_date={cutoff.date().isoformat()}"
                            break

            if is_future:
                stats["excluded_future"] += 1
                if self.audit:
                    self.audit.log(
                        stage="LEAKAGE_GUARD",
                        event_type="FUTURE_RECORD_EXCLUDED",
                        status="BLOCKED_LEAKAGE",
                        source_type=source_label,
                        record_id=str(row.get("record_id") or row.get("assessment_id") or row.get("appraisal_id") or ""),
                        details={"reason": future_reason},
                    )
                if raise_on_future:
                    raise LeakageViolationError(
                        f"Point-in-time leakage violation in {source_label}: {future_reason}"
                    )
                continue

            cleaned = dict(row)
            if strip_forbidden_fields:
                for bad_key in list(cleaned.keys()):
                    if bad_key in FORBIDDEN_LEAKAGE_FIELDS:
                        del cleaned[bad_key]
                        stats["stripped_leakage_keys"] += 1

            eligible.append(cleaned)
            stats["kept"] += 1

        return eligible, stats

    def assert_no_forbidden_keys(self, payload: Mapping[str, Any], context_label: str = "payload") -> None:
        """Explicit assertion used in tests and strict online serving boundaries."""
        found = sorted(FORBIDDEN_LEAKAGE_FIELDS.intersection(payload.keys()))
        if found:
            raise LeakageViolationError(
                f"Forbidden post-outcome leakage fields detected in {context_label}: {found}"
            )




    def verify_clean(
        self,
        records: Sequence[Mapping[str, Any]],
        as_of_timestamp: Union[str, datetime],
        *,
        timestamp_fields: Sequence[str] = ("event_timestamp", "available_at", "assessed_at"),
        date_fields: Sequence[str] = ("completed_date",),
        require_timestamp: bool = False,
    ) -> bool:
        """
        Independent post-filter check used to *derive* ``leakage_guard_verified``: True only if no record still
        carries a forbidden post-outcome key or an effective time after the cutoff.
        """
        cutoff = parse_utc_timestamp(as_of_timestamp)
        if cutoff is None:
            return False
        for row in records:
            if any(k in FORBIDDEN_LEAKAGE_FIELDS for k in row):
                return False
            if require_timestamp and not _has_effective_time(row, timestamp_fields, date_fields):
                return False
            for f in timestamp_fields:
                ts = parse_utc_timestamp(row.get(f)) if row.get(f) else None
                if ts is not None and ts > cutoff:
                    return False
            for f in date_fields:
                d = parse_iso_date(row.get(f)) if row.get(f) else None
                if d is not None and d > cutoff.date():
                    return False
        return True


def _has_effective_time(row: Mapping[str, Any], timestamp_fields: Sequence[str], date_fields: Sequence[str]) -> bool:
    """True when the row carries at least one non-blank effective-time field."""
    return any(row.get(f) is not None and str(row.get(f)).strip() for f in (*timestamp_fields, *date_fields))
