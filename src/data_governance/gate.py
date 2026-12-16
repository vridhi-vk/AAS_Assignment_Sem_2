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
from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional

from src.data_governance.audit import safe_ref
from src.data_governance.feedback_conflicts import explicit_contradiction
from src.data_governance.privacy import (  # noqa: F401  (re-exported for backward compatibility)
    AADHAAR_RE, EMAIL_RE, PAN_RE, PHONE_RE, PII_PATTERNS, SENSITIVE_KEYS, name_pattern, redact_text, scrub as _scrub,
)
from src.data_governance.schedule_rules import (
    SCHEDULE_SOURCES, validate_learning_hours, validate_schedule_record,
)
from src.data_governance.schema_rules import (  # noqa: F401  (REQUIRED_FIELDS re-exported)
    REQUIRED_FIELDS, SCENARIO_TYPES, is_missing as _is_missing, missing_required_fields, valid_iso_date as _valid_iso_date,
    valid_timestamp as _valid_timestamp, validate_schema,
)
from src.data_governance.source_completeness import SCHEDULE_FEEDS, unavailable_mandatory_feeds
from src.data_governance.versioning import JDVersionRegistry
from src.data_ingestion.storage.validation_contract import BronzeRecord, ValidationDecision
from src.data_ingestion.utils.audit_logger import utc_now_iso


# Kept stable: downstream audit consumers and existing tests pin this identifier.
GATE_VERSION = "member3-quality-gate-1.2.0"
# Version of the rule catalogue (schema/version/privacy/conflict rules) applied by this gate.
RULESET_VERSION = "m3-rules-2.0.0"
SCHEMA_CONTRACT_VERSION = "2.0.0"


BLOCKING_PREFIXES = (
    "PAYLOAD_", "MISSING_", "INVALID_", "NON_", "RECORD_ID_",
    "TARGET_ROLE_", "PROMOTION_", "POC_", "JD_", "COMPETENCY_",
    "FEEDBACK_", "CONTRADICTORY_", "SCHEDULE_", "APPROVED_LEAVE_",
    "MALFORMED_EMPLOYEE_", "EMPLOYEE_PROFILE_", "RUBRIC_", "DUPLICATE_",
    "GATE_", "CURRENT_ROLE_",
)
# Review flags (REVIEW_REQUIRED:*) and PII masking notes are non-blocking: they yield WARN.


def _blocking(code: str) -> bool:
    return code.startswith(BLOCKING_PREFIXES)


class Member3QualityGate:
    """Concrete implementation of src.data_ingestion.storage.validation_contract.ValidationGate."""

    def __init__(self, audit_path: Optional[Path] = None, metrics_version: str = "1.0.0") -> None:
        self.audit_path = Path(audit_path) if audit_path else Path("logs/member3_quality_gate.jsonl")
        self.metrics_version = metrics_version
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)

    def _audit(
        self,
        record: BronzeRecord,
        status: str,
        violations: list[str],
        pii_fields: list[str],
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        # Backward-compatible fields first; additive governance fields below.
        outcome = {"PASS": "ACCEPTED", "WARN": "ACCEPTED_WITH_REVIEW_FLAGS", "QUARANTINE": "REJECTED_TO_QUARANTINE"}
        recovery = bool((context or {}).get("recovery_attempt"))
        event = {
            "timestamp": utc_now_iso(),
            "gate_version": GATE_VERSION,
            "ruleset_version": RULESET_VERSION,
            "schema_version": SCHEMA_CONTRACT_VERSION,
            "metrics_version": self.metrics_version,
            "event_type": "RECORD_REPROCESSED" if recovery else "RECORD_VALIDATED",
            "run_id": record.ingestion_run_id,
            "bronze_record_id": record.bronze_record_id,
            "record_id": record.record_id,
            "employee_id": record.employee_id,
            "employee_ref": safe_ref(record.employee_id),
            "source_id": record.source_id,
            "dataset_version": record.dataset_version,
            "ingestion_run_id": record.ingestion_run_id,
            "payload_hash_sha256": record.payload_hash_sha256,
            "status": status,
            "violations": violations,
            "violation_codes": violations,
            "quarantine_decision": status == "QUARANTINE",
            "processing_outcome": outcome.get(status, status),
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
        """
        Validate and scrub one Bronze record.

        An unexpected internal failure never propagates raw payload content: the record is
        quarantined with a content-free ``GATE_INTERNAL_ERROR:<ExceptionType>`` code.
        """
        try:
            decision = self._evaluate(record, context or {})
        except Exception as exc:  # noqa: BLE001 - fail closed, never leak payload via exception text
            decision = ValidationDecision(
                bronze_record_id=record.bronze_record_id,
                status="QUARANTINE",
                scrubbed_payload={},
                violations=[f"GATE_INTERNAL_ERROR:{type(exc).__name__}"],
                pii_masked_fields=[],
                gate_version=GATE_VERSION,
            )
        self._audit(record, decision.status, decision.violations, decision.pii_masked_fields, context)
        return decision

    def _evaluate(
        self,
        record: BronzeRecord,
        context: Dict[str, Any],
    ) -> ValidationDecision:
        raw = copy.deepcopy(record.payload)
        violations: list[str] = []
        owner_names: list[str] = []
        if record.employee_id:
            known = (context.get("employee_names") or {}).get(str(record.employee_id))
            if known:
                owner_names.append(known)
            if isinstance(raw, dict) and isinstance(raw.get("display_name"), str):
                owner_names.append(raw["display_name"])
        scrubbed, pii_fields, pii_types = _scrub(raw, names=name_pattern(owner_names))

        # 1. Common envelope / payload integrity checks.
        if not isinstance(raw, dict):
            violations.append("PAYLOAD_NOT_OBJECT")
            raw = {}
            scrubbed = {}
        for field in missing_required_fields(
            record.source_id, raw, include_silver_contract=bool(context.get("enforce_silver_contract"))
        ):
            violations.append(f"MISSING_REQUIRED_FIELD:{field}")
        violations.extend(validate_schema(record.source_id, raw))

        if raw.get("record_id") is not None and str(raw["record_id"]) != record.record_id:
            violations.append("RECORD_ID_ENVELOPE_MISMATCH")

        # Batch-level duplicate identifiers (both copies are held: neither is silently preferred).
        for label, values in (context.get("duplicate_identifiers", {}).get(record.source_id, {}) or {}).items():
            key = "|".join(str(raw.get(col)) for col in label.split("+"))
            if key in values:
                violations.append(f"DUPLICATE_IDENTIFIER:{label}")

        as_of = context.get("as_of")
        if isinstance(as_of, str):
            as_of = date.fromisoformat(as_of[:10])
        jd_registry: Optional[JDVersionRegistry] = context.get("jd_registry")
        if jd_registry is None and context.get("active_jd_versions"):
            jd_registry = JDVersionRegistry.from_active_pairs(context["active_jd_versions"])

        # 2. Domain/type/range checks for the feeds that drive employee journeys.
        if record.source_id == "DS01":
            scenario = raw.get("scenario_type")
            if scenario not in SCENARIO_TYPES:
                violations.append("INVALID_SCENARIO_TYPE")
            hours_blocking, hours_review = validate_learning_hours(raw.get("weekly_learning_hours"))
            violations.extend(hours_blocking)
            violations.extend(hours_review)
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
            # Case 2 compares the CURRENT and the target JD: the current role must exist in the JD catalogue.
            if (scenario == "PROMOTION" and jd_registry is not None and jd_registry.entries
                    and not _is_missing(raw.get("current_role_id"))
                    and not jd_registry.has_jd(str(raw["current_role_id"]))):
                violations.append("CURRENT_ROLE_JD_NOT_FOUND")
            # Case 3: the PoC / assignment the profile points at must exist (DS11 brief or DS12 assignment).
            if (scenario == "POC_SHIFT" and context.get("poc_assignment_ids_available")
                    and not _is_missing(raw.get("target_role_id"))
                    and str(raw["target_role_id"]) not in context.get("poc_assignment_ids", set())):
                violations.append("POC_TARGET_ASSIGNMENT_NOT_FOUND")

            active_jds = set(context.get("active_jd_versions", set()))
            if scenario in {"ONBOARDING", "PROMOTION"} and raw.get("target_role_id"):
                active_ids = {jd_id for jd_id, _version in active_jds}
                if active_ids and raw["target_role_id"] not in active_ids:
                    violations.append("TARGET_ROLE_JD_NOT_FOUND")
                elif active_ids and context.get("jd_registry") is not None and not _is_missing(
                    raw.get("source_version")
                ):
                    # The employee journey must reference the in-force version of the target JD.
                    for code in jd_registry.evaluate_reference(  # type: ignore[union-attr]
                        raw["target_role_id"], raw.get("source_version"), as_of
                    ):
                        violations.append(code)

        if record.source_id == "DS03":
            if not isinstance(raw.get("required_skills"), list):
                violations.append("JD_REQUIRED_SKILLS_NOT_ARRAY")
            if (
                (not _is_missing(raw.get("effective_from")) or raw.get("is_active"))
                and not _valid_iso_date(raw.get("effective_from"))
            ):
                violations.append("INVALID_JD_EFFECTIVE_DATE")
            if jd_registry is not None and context.get("jd_registry") is not None:
                for code in jd_registry.check_entry(str(raw.get("jd_id")), str(raw.get("jd_version"))):
                    if code not in violations:
                        violations.append(code)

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
            if context.get("jd_registry") is not None and jd_registry is not None and (
                context["jd_registry"].entries
            ):
                # Fine-grained reasons (missing / unknown / superseded / future-effective /
                # ambiguous) from the central registry, in addition to the legacy codes above.
                for code in jd_registry.evaluate_reference(raw.get("jd_id"), raw.get("jd_version"), as_of):
                    if code == "JD_NOT_FOUND" and "COMPETENCY_JD_NOT_FOUND" in violations:
                        continue
                    if code not in violations:
                        violations.append(code)
                if (
                    any(c in violations for c in ("JD_VERSION_SUPERSEDED", "JD_VERSION_INACTIVE", "JD_VERSION_UNKNOWN"))
                    and "COMPETENCY_STALE_JD_VERSION" not in violations
                    and "COMPETENCY_JD_NOT_FOUND" not in violations
                ):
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

            # Approved rubric metadata is the source of truth: a non-empty rubric_version alone
            # is not proof of validity. Enforced whenever the registry is supplied or required.
            registry = context.get("rubric_registry")
            if registry is not None:
                for code in registry.evaluate(
                    rubric_id, rubric_version, module_id, raw.get("designated_reviewer_role"), as_of
                ):
                    if code not in violations:
                        violations.append(code)
            elif context.get("rubric_registry_required"):
                violations.append("RUBRIC_REGISTRY_UNAVAILABLE")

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
            # Explicit contradictory HR evidence in the supplied EMP104 fixture.
            if explicit_contradiction(raw, rating_value):
                violations.append("CONTRADICTORY_HR_FEEDBACK")
            # Cross-record / semantic conflicts are never auto-resolved: flag for human review with
            # provenance (record ids) in the review queue; no reviewer view is chosen or dropped.
            for finding in (context.get("feedback_conflicts", {}) or {}).get(record.record_id, []):
                code = finding.code()
                if code not in violations:
                    violations.append(code)

        if record.source_id in SCHEDULE_SOURCES:
            schedule_blocking, schedule_review = validate_schedule_record(record.source_id, raw)
            violations.extend(c for c in schedule_blocking if c not in violations)
            violations.extend(c for c in schedule_review if c not in violations)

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

        # 3b. Missing mandatory schedule feeds must not be silently read as zero/unrestricted
        # availability: employee profiles are flagged for review so downstream consumers can see it.
        if record.source_id == "DS01":
            unavailable = unavailable_mandatory_feeds(context.get("source_completeness"), SCHEDULE_FEEDS)
            if unavailable:
                violations.append("REVIEW_REQUIRED:MANDATORY_SOURCE_UNAVAILABLE:" + ",".join(unavailable))

        # 4. PII is masked before any downstream consumer. PII alone is a WARN,
        # unless another blocking issue (e.g. EMP104 contradiction) requires quarantine.
        if pii_types:
            violations.append("PII_DETECTED_AND_MASKED:" + ",".join(sorted(set(pii_types))))

        blocking = [v for v in violations if _blocking(v)]
        status = "QUARANTINE" if blocking else ("WARN" if violations else "PASS")

        return ValidationDecision(
            bronze_record_id=record.bronze_record_id,
            status=status,
            scrubbed_payload=scrubbed,
            violations=violations,
            pii_masked_fields=sorted(set(pii_fields)),
            gate_version=GATE_VERSION,
        )
