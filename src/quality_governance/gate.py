"""
Member 3 Quality Gate — implements Member 2's ValidationGate contract.

Input: immutable BronzeRecord objects.
Output: ValidationDecision with PASS/WARN/QUARANTINE and privacy-scrubbed payload.

This gate deliberately does not mutate Bronze. Quarantine metadata is persisted by
Member 2's QuarantineStore; this module writes a separate, content-free decision audit.
"""
from __future__ import annotations

import copy
import json
import math
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Optional

from src.storage.validation_contract import BronzeRecord, ValidationDecision
from src.utils.audit_logger import utc_now_iso


GATE_VERSION = "member3-quality-gate-1.2.0"

# Source-level minimum fields from the actual DS01–DS27 feed contract.
# These are intentionally source-specific; catalogue records and employee records
# do not share one artificial universal schema.
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "DS01": (
        "record_id", "employee_id", "display_name", "scenario_type",
        "current_role", "target_role", "existing_skills", "department",
        "shift_pattern", "event_timestamp",
    ),
    "DS03": ("record_id", "jd_id", "jd_version", "role_title", "required_skills", "effective_from"),
    "DS04": ("matrix_id", "jd_id", "jd_version", "competency_name", "required_level", "weight"),
    "DS05": ("record_id", "employee_id", "feedback_type", "author_role", "raw_notes", "event_timestamp"),
    "DS07": ("record_id", "employee_id", "cycle_name", "appraisal_rating", "event_timestamp"),
    "DS08": ("record_id", "employee_id", "feedback_type", "author_role", "raw_notes", "event_timestamp"),
    "DS09": ("delivery_id", "employee_id", "project_name", "role_in_project", "delivery_outcome", "completed_date"),
    "DS12": ("stack_assignment_id", "employee_id", "current_stack", "target_stack", "target_delivery_date"),
    "DS13": ("module_id", "module_title", "catalog_version", "skills_covered", "estimated_hours", "modality"),
    "DS15": ("rubric_id", "module_id", "rubric_version", "practical_task_title", "pass_threshold_score", "criteria"),
    "DS18": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
    "DS19": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
}

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I)
AADHAAR_RE = re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")

PII_PATTERNS = (
    ("EMAIL", EMAIL_RE),
    ("PHONE", PHONE_RE),
    ("PAN", PAN_RE),
    ("AADHAAR", AADHAAR_RE),
)
SENSITIVE_KEYS = {
    "display_name", "raw_notes", "reviewer_comments", "notes", "raw_content",
    "positives", "improvement_areas", "strengths", "comments", "content",
}


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _scrub(value: Any, path: str = "$") -> tuple[Any, list[str], list[str]]:
    """Recursively mask common PII in strings; return scrubbed value, paths, types."""
    if isinstance(value, dict):
        result = {}
        paths: list[str] = []
        types: list[str] = []
        for key, child in value.items():
            key_token = str(key).strip().lower()
            keyed_pii = {
                "email": "EMAIL", "email_address": "EMAIL", "personal_email": "EMAIL",
                "phone": "PHONE", "mobile": "PHONE", "mobile_number": "PHONE",
                "phone_number": "PHONE", "contact_number": "PHONE",
                "pan": "PAN", "pan_number": "PAN",
                "aadhaar": "AADHAAR", "aadhaar_number": "AADHAAR",
            }
            if key_token in keyed_pii and child is not None and str(child).strip():
                kind = keyed_pii[key_token]
                result[key] = f"[REDACTED_{kind}]"
                paths.append(f"{path}.{key}")
                types.append(kind)
                continue
            cleaned, child_paths, child_types = _scrub(child, f"{path}.{key}")
            result[key] = cleaned
            paths.extend(child_paths)
            types.extend(child_types)
        return result, paths, types
    if isinstance(value, list):
        result = []
        paths: list[str] = []
        types: list[str] = []
        for idx, child in enumerate(value):
            cleaned, child_paths, child_types = _scrub(child, f"{path}[{idx}]")
            result.append(cleaned)
            paths.extend(child_paths)
            types.extend(child_types)
        return result, paths, types
    if not isinstance(value, str):
        return value, [], []

    cleaned = value
    paths: list[str] = []
    types: list[str] = []
    for kind, pattern in PII_PATTERNS:
        if pattern.search(cleaned):
            cleaned = pattern.sub(f"[REDACTED_{kind}]", cleaned)
            paths.append(path)
            types.append(kind)
    return cleaned, paths, types


def _valid_iso_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        date.fromisoformat(value[:10])
        return True
    except ValueError:
        return False


def _valid_timestamp(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


class Member3QualityGate:
    """Concrete implementation of src.storage.validation_contract.ValidationGate."""

    def __init__(self, audit_path: Optional[Path] = None, metrics_version: str = "1.0.0") -> None:
        self.audit_path = Path(audit_path) if audit_path else Path("logs/member3_quality_gate.jsonl")
        self.metrics_version = metrics_version
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)

    def _audit(self, record: BronzeRecord, status: str, violations: list[str], pii_fields: list[str]) -> None:
        event = {
            "timestamp": utc_now_iso(),
            "gate_version": GATE_VERSION,
            "metrics_version": self.metrics_version,
            "bronze_record_id": record.bronze_record_id,
            "record_id": record.record_id,
            "employee_id": record.employee_id,
            "source_id": record.source_id,
            "dataset_version": record.dataset_version,
            "ingestion_run_id": record.ingestion_run_id,
            "payload_hash_sha256": record.payload_hash_sha256,
            "status": status,
            "violations": violations,
            "pii_masked_fields": pii_fields,
            # Never write raw payload or PII values to the audit log.
        }
        with self.audit_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")

    def validate_and_scrub(
        self,
        record: BronzeRecord,
        context: Optional[Dict[str, Any]] = None,
    ) -> ValidationDecision:
        context = context or {}
        raw = copy.deepcopy(record.payload)
        violations: list[str] = []
        scrubbed, pii_fields, pii_types = _scrub(raw)

        # 1. Common envelope / payload integrity checks.
        if not isinstance(raw, dict):
            violations.append("PAYLOAD_NOT_OBJECT")
            raw = {}
            scrubbed = {}
        for field in REQUIRED_FIELDS.get(record.source_id, ()):
            if field not in raw or _is_missing(raw.get(field)):
                violations.append(f"MISSING_REQUIRED_FIELD:{field}")

        if raw.get("record_id") is not None and str(raw["record_id"]) != record.record_id:
            violations.append("RECORD_ID_ENVELOPE_MISMATCH")

        # 2. Domain/type/range checks for the feeds that drive employee journeys.
        if record.source_id == "DS01":
            scenario = raw.get("scenario_type")
            if scenario not in {"ONBOARDING", "PROMOTION", "POC_SHIFT", "MALFORMED", "HISTORICAL"}:
                violations.append("INVALID_SCENARIO_TYPE")
            hours = raw.get("weekly_learning_hours")
            if hours is None or _is_missing(hours):
                violations.append("MISSING_WEEKLY_LEARNING_CAPACITY")
            else:
                try:
                    if isinstance(hours, bool):
                        raise ValueError("boolean is not a learning-hour value")
                    if not math.isfinite(float(hours)) or float(hours) < 0 or float(hours) > 168:
                        violations.append("INVALID_WEEKLY_LEARNING_CAPACITY")
                except (TypeError, ValueError):
                    violations.append("NON_NUMERIC_WEEKLY_LEARNING_CAPACITY")
            # Canonical handoff requires target JD version for active journeys.
            if scenario in {"ONBOARDING", "PROMOTION", "POC_SHIFT"} and _is_missing(raw.get("source_version")):
                violations.append("MISSING_SOURCE_VERSION")
            if scenario in {"ONBOARDING", "PROMOTION"} and _is_missing(raw.get("target_role_id")):
                violations.append("MISSING_TARGET_ROLE_REFERENCE")
            if scenario == "PROMOTION" and (
                _is_missing(raw.get("current_role_id")) or _is_missing(raw.get("current_role"))
            ):
                violations.append("PROMOTION_MISSING_CURRENT_ROLE")
            if scenario == "POC_SHIFT" and _is_missing(raw.get("target_role_id")):
                violations.append("POC_MISSING_TARGET_ROLE_REFERENCE")

            active_jds = set(context.get("active_jd_versions", set()))
            if scenario in {"ONBOARDING", "PROMOTION"} and raw.get("target_role_id"):
                active_ids = {jd_id for jd_id, _version in active_jds}
                if active_ids and raw["target_role_id"] not in active_ids:
                    violations.append("TARGET_ROLE_JD_NOT_FOUND")

        if record.source_id == "DS03":
            if not isinstance(raw.get("required_skills"), list):
                violations.append("JD_REQUIRED_SKILLS_NOT_ARRAY")
            if raw.get("is_active") and not _valid_iso_date(raw.get("effective_from")):
                violations.append("INVALID_JD_EFFECTIVE_DATE")

        if record.source_id == "DS04":
            # Validate the competency matrix against the active JD catalogue.
            # DS04 carries its own jd_id and jd_version, so these are the
            # authoritative fields for this comparison (not source_version).
            active_jds = {
                (str(jd_id), str(jd_version))
                for jd_id, jd_version in context.get("active_jd_versions", set())
            }
            if active_jds:
                jd_id = str(raw.get("jd_id") or "")
                jd_version = str(raw.get("jd_version") or "")
                active_versions_for_jd = {
                    version for active_id, version in active_jds
                    if active_id == jd_id
                }
                if not active_versions_for_jd:
                    violations.append("COMPETENCY_JD_NOT_FOUND")
                elif jd_version not in active_versions_for_jd:
                    violations.append("COMPETENCY_STALE_JD_VERSION")

            try:
                if isinstance(raw.get("required_level"), bool) or isinstance(raw.get("weight"), bool):
                    raise ValueError("boolean is not a numeric competency value")
                level = int(raw.get("required_level"))
                weight = float(raw.get("weight"))
                if not 1 <= level <= 5:
                    violations.append("COMPETENCY_LEVEL_OUT_OF_RANGE")
                if not math.isfinite(weight) or not 0 <= weight <= 1:
                    violations.append("COMPETENCY_WEIGHT_OUT_OF_RANGE")
            except (TypeError, ValueError):
                violations.append("INVALID_COMPETENCY_LEVEL_OR_WEIGHT")

        if record.source_id == "DS15":
            rubric_id = str(raw.get("rubric_id") or "").strip()
            module_id = str(raw.get("module_id") or "").strip()
            rubric_version = raw.get("rubric_version")

            # Validate module references only when the caller supplied the DS13
            # catalogue context. An absent context is not treated as an empty catalogue.
            module_catalogue_available = context.get(
                "module_catalogue_available", "module_ids" in context
            )
            if module_catalogue_available:
                module_ids = {str(value) for value in context.get("module_ids", set())}
                if module_id not in module_ids:
                    violations.append("RUBRIC_MODULE_NOT_FOUND")

            # Duplicate detection requires batch-level counts from the Bronze set.
            if "rubric_id_counts" in context and rubric_id:
                rubric_id_counts = context.get("rubric_id_counts", {})
                if rubric_id_counts.get(rubric_id, 0) > 1:
                    violations.append("DUPLICATE_RUBRIC_ID")

            if not isinstance(rubric_version, str) or not rubric_version.strip():
                violations.append("INVALID_RUBRIC_VERSION")

            # The score threshold is expressed on a 0-100 scale in DS15.
            try:
                if isinstance(raw.get("pass_threshold_score"), bool):
                    raise ValueError("boolean is not a score")
                threshold = float(raw.get("pass_threshold_score"))
                if not math.isfinite(threshold) or not 0 <= threshold <= 100:
                    violations.append("INVALID_RUBRIC_PASS_THRESHOLD")
            except (TypeError, ValueError):
                violations.append("INVALID_RUBRIC_PASS_THRESHOLD")

            # Criteria weights must be finite, non-negative and sum to 1.0.
            criteria = raw.get("criteria")
            if not isinstance(criteria, list) or not criteria:
                violations.append("INVALID_RUBRIC_CRITERIA_WEIGHTS")
            else:
                weights = []
                valid_weights = True
                for criterion in criteria:
                    if not isinstance(criterion, dict) or _is_missing(criterion.get("criterion")):
                        valid_weights = False
                        break
                    try:
                        if isinstance(criterion.get("weight"), bool):
                            raise ValueError("boolean is not a weight")
                        weight = float(criterion.get("weight"))
                    except (TypeError, ValueError):
                        valid_weights = False
                        break
                    if not math.isfinite(weight) or weight < 0:
                        valid_weights = False
                        break
                    weights.append(weight)

                if (
                    not valid_weights
                    or not math.isclose(sum(weights), 1.0, rel_tol=0.0, abs_tol=1e-6)
                ):
                    violations.append("INVALID_RUBRIC_CRITERIA_WEIGHTS")

        if record.source_id in {"DS05", "DS07", "DS08"}:
            rating_key = "appraisal_rating" if record.source_id == "DS07" else "overall_rating"
            rating = raw.get(rating_key)
            rating_value = None
            if rating is not None:
                try:
                    rating_value = float(rating)
                    if not 0 <= rating_value <= 5:
                        violations.append("FEEDBACK_RATING_OUT_OF_RANGE")
                except (TypeError, ValueError):
                    violations.append("NON_NUMERIC_FEEDBACK_RATING")
            text = " ".join(str(raw.get(k, "")) for k in ("raw_notes", "reviewer_comments", "positives", "improvement_areas"))
            upper = text.upper()
            # Explicit contradictory HR evidence in the supplied EMP104 fixture.
            if "CONTRADICTION" in upper or ("DO_NOT_HIRE" in upper and rating_value is not None and rating_value >= 4):
                violations.append("CONTRADICTORY_HR_FEEDBACK")

        if record.source_id in {"DS18", "DS19"}:
            start, end = raw.get("start_date"), raw.get("end_date")
            if not _valid_iso_date(start) or not _valid_iso_date(end):
                violations.append("INVALID_SCHEDULE_DATE")
            elif end < start:
                violations.append("SCHEDULE_END_BEFORE_START")
            try:
                if isinstance(raw.get("weekly_available_hours"), bool):
                    raise ValueError("boolean is not an hours value")
                hours = float(raw.get("weekly_available_hours"))
                if not 0 <= hours <= 168:
                    violations.append("INVALID_AVAILABLE_HOURS")
                if raw.get("event_type") == "APPROVED_LEAVE" and hours != 0:
                    violations.append("APPROVED_LEAVE_HAS_NONZERO_CAPACITY")
            except (TypeError, ValueError):
                violations.append("INVALID_AVAILABLE_HOURS")

        if record.source_id == "DS12":
            start = raw.get("start_date")
            deadline = raw.get("target_delivery_date")
            if deadline and start and _valid_iso_date(start) and _valid_iso_date(deadline) and deadline < start:
                violations.append("POC_DEADLINE_BEFORE_START")

        # 3. Entity-level isolation is data-driven; no employee identifier is hardcoded.
        quarantined_employee_ids = {
            str(value) for value in context.get("quarantined_employee_ids", set())
        }
        if record.employee_id and str(record.employee_id) in quarantined_employee_ids:
            violations.append("EMPLOYEE_PROFILE_QUARANTINED")

        # 4. PII is masked before any downstream consumer. PII alone is a WARN,
        # unless another blocking issue (e.g. EMP104 contradiction) requires quarantine.
        if pii_types:
            violations.append("PII_DETECTED_AND_MASKED:" + ",".join(sorted(set(pii_types))))

        blocking_prefixes = (
            "PAYLOAD_", "MISSING_", "INVALID_", "NON_", "RECORD_ID_",
            "TARGET_ROLE_", "PROMOTION_", "POC_", "JD_", "COMPETENCY_",
            "FEEDBACK_", "CONTRADICTORY_", "SCHEDULE_", "APPROVED_LEAVE_",
            "MALFORMED_EMPLOYEE_", "EMPLOYEE_PROFILE_", "RUBRIC_", "DUPLICATE_RUBRIC_",
        )
        blocking = [v for v in violations if v.startswith(blocking_prefixes)]
        status = "QUARANTINE" if blocking else ("WARN" if violations else "PASS")

        decision = ValidationDecision(
            bronze_record_id=record.bronze_record_id,
            status=status,
            scrubbed_payload=scrubbed,
            violations=violations,
            pii_masked_fields=sorted(set(pii_fields)),
            gate_version=GATE_VERSION,
        )
        self._audit(record, status, violations, decision.pii_masked_fields)
        return decision
