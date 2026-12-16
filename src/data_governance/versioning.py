"""
JD and evaluation-rubric version registries (Member 3 source of truth for version validity).

* ``JDVersionRegistry`` is built from the DS03 job-description feed (the repository's existing
  authoritative JD catalogue). A reference is valid only if the exact (jd_id, jd_version) is
  registered, in force, not superseded and not future-effective.
* ``RubricRegistry`` is loaded from approved rubric metadata (``schemas/rubric_registry.json``).
  A non-empty ``rubric_version`` in a DS15 record is NOT proof of validity: the (rubric_id,
  rubric_version) pair must be APPROVED, effective on the reference date and not superseded.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from src.data_governance.schema_rules import is_missing, valid_iso_date

VERSION_RE = re.compile(r"^v?\d+(?:\.\d+){0,2}$", re.I)


def _to_date(value: Any) -> Optional[date]:
    if isinstance(value, str) and valid_iso_date(value):
        return date.fromisoformat(value[:10])
    return None


@dataclass(frozen=True)
class JDVersionEntry:
    jd_id: str
    jd_version: str
    is_active: bool
    effective_from: Optional[date]
    effective_to: Optional[date]
    effective_from_valid: bool
    version_valid: bool
    superseded_by: Optional[str]


class JDVersionRegistry:
    def __init__(self, entries: Iterable[JDVersionEntry]) -> None:
        self.entries = list(entries)
        self._by_id: dict[str, list[JDVersionEntry]] = {}
        for entry in self.entries:
            self._by_id.setdefault(entry.jd_id, []).append(entry)

    @classmethod
    def from_payloads(cls, payloads: Iterable[Mapping[str, Any]]) -> "JDVersionRegistry":
        entries = []
        for p in payloads:
            if not isinstance(p, Mapping) or is_missing(p.get("jd_id")) or is_missing(p.get("jd_version")):
                continue
            effective_from = _to_date(p.get("effective_from"))
            effective_to = _to_date(p.get("effective_to")) if not is_missing(p.get("effective_to")) else None
            entries.append(JDVersionEntry(
                jd_id=str(p["jd_id"]), jd_version=str(p["jd_version"]),
                is_active=bool(p.get("is_active", True)),
                effective_from=effective_from, effective_to=effective_to,
                effective_from_valid=effective_from is not None,
                version_valid=bool(VERSION_RE.match(str(p["jd_version"]).strip())),
                superseded_by=str(p["superseded_by"]) if not is_missing(p.get("superseded_by")) else None,
            ))
        return cls(entries)

    @classmethod
    def from_active_pairs(cls, pairs: Iterable[tuple[str, str]]) -> "JDVersionRegistry":
        """Backward-compatible registry from the legacy ``active_jd_versions`` context."""
        return cls(JDVersionEntry(str(i), str(v), True, None, None, True, True, None) for i, v in pairs)

    def has_jd(self, jd_id: str) -> bool:
        """True when any version of ``jd_id`` is registered (active or not)."""
        return bool(self._by_id.get(str(jd_id)))

    def active_pairs(self) -> set[tuple[str, str]]:
        return {(e.jd_id, e.jd_version) for e in self.entries if e.is_active}

    def duplicate_active_ids(self) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for jd_id, entries in self._by_id.items():
            versions = sorted({e.jd_version for e in entries if e.is_active})
            if len(versions) > 1:
                result[jd_id] = versions
        return result

    def check_entry(self, jd_id: str, jd_version: str) -> list[str]:
        """Self-consistency of one DS03 record against the registry (blocking codes)."""
        codes: list[str] = []
        entry = next((e for e in self._by_id.get(jd_id, []) if e.jd_version == jd_version), None)
        if entry is None:
            return codes
        if not entry.version_valid:
            codes.append("INVALID_JD_VERSION_FORMAT")
            if entry.is_active:
                codes.append("JD_INVALID_ACTIVE_VERSION")
        if entry.is_active and not entry.effective_from_valid:
            codes.append("JD_INVALID_ACTIVE_VERSION")
        if jd_id in self.duplicate_active_ids() and entry.is_active:
            codes.append("JD_DUPLICATE_ACTIVE_VERSION")
        return codes

    def evaluate_reference(self, jd_id: Any, jd_version: Any, as_of: Optional[date] = None) -> list[str]:
        """Validate a reference (jd_id, jd_version) made by a competency/employee record."""
        as_of = as_of or date.today()
        if is_missing(jd_version):
            return ["JD_VERSION_MISSING"]
        jd_id, jd_version = str(jd_id or ""), str(jd_version)
        versions = self._by_id.get(jd_id)
        if not versions:
            return ["JD_NOT_FOUND"]
        entry = next((e for e in versions if e.jd_version == jd_version), None)
        if entry is None:
            return ["JD_VERSION_UNKNOWN"]
        codes: list[str] = []
        if jd_id in self.duplicate_active_ids():
            codes.append("JD_DUPLICATE_ACTIVE_VERSION")
        if not entry.is_active or (entry.effective_to and entry.effective_to < as_of) or entry.superseded_by:
            later = any(
                e is not entry and e.effective_from and entry.effective_from and e.effective_from > entry.effective_from
                for e in versions
            )
            codes.append("JD_VERSION_SUPERSEDED" if (later or entry.superseded_by or entry.effective_to)
                         else "JD_VERSION_INACTIVE")
        elif entry.effective_from and entry.effective_from > as_of:
            codes.append("JD_VERSION_NOT_YET_EFFECTIVE")
        elif not entry.effective_from_valid:
            codes.append("JD_INVALID_ACTIVE_VERSION")
        return codes


# --------------------------------------------------------------------------
# Rubric registry
# --------------------------------------------------------------------------
APPROVED_STATUS = "APPROVED"


@dataclass(frozen=True)
class RubricEntry:
    rubric_id: str
    rubric_version: str
    module_id: Optional[str]
    status: str
    effective_from: Optional[date]
    effective_to: Optional[date]
    superseded_by: Optional[str]
    reviewer_roles: tuple[str, ...]
    dates_valid: bool


class RubricRegistry:
    def __init__(self, entries: Iterable[RubricEntry], registry_version: str = "unknown") -> None:
        self.registry_version = registry_version
        self.entries = list(entries)
        self._index = {(e.rubric_id, e.rubric_version): e for e in self.entries}
        self._ids = {e.rubric_id for e in self.entries}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RubricRegistry":
        entries = []
        for item in data.get("rubrics", []):
            frm, to = item.get("effective_from"), item.get("effective_to")
            dates_valid = _to_date(frm) is not None and (is_missing(to) or _to_date(to) is not None)
            entries.append(RubricEntry(
                rubric_id=str(item.get("rubric_id", "")), rubric_version=str(item.get("rubric_version", "")),
                module_id=item.get("module_id"), status=str(item.get("status", "")).upper(),
                effective_from=_to_date(frm), effective_to=_to_date(to) if not is_missing(to) else None,
                superseded_by=item.get("superseded_by"),
                reviewer_roles=tuple(str(r) for r in item.get("reviewer_roles", [])),
                dates_valid=dates_valid,
            ))
        return cls(entries, str(data.get("registry_version", "unknown")))

    @classmethod
    def from_file(cls, path: Path) -> "RubricRegistry":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def evaluate(
        self,
        rubric_id: Any,
        rubric_version: Any,
        module_id: Any = None,
        reviewer_role: Any = None,
        as_of: Optional[date] = None,
    ) -> list[str]:
        """Return blocking RUBRIC_* codes; an empty list means the rubric metadata is approved and in force."""
        as_of = as_of or date.today()
        rubric_id, rubric_version = str(rubric_id or "").strip(), str(rubric_version or "").strip()
        if rubric_id not in self._ids:
            return ["RUBRIC_NOT_REGISTERED"]
        entry = self._index.get((rubric_id, rubric_version))
        if entry is None:
            return ["RUBRIC_VERSION_NOT_APPROVED"]
        codes: list[str] = []
        if not entry.dates_valid:
            codes.append("RUBRIC_EFFECTIVE_DATE_INVALID")
        if entry.status != APPROVED_STATUS:
            codes.append("RUBRIC_NOT_APPROVED")
        if entry.status == "SUPERSEDED" or entry.superseded_by:
            codes.append("RUBRIC_VERSION_SUPERSEDED")
        if entry.dates_valid:
            if entry.effective_from and entry.effective_from > as_of:
                codes.append("RUBRIC_NOT_YET_EFFECTIVE")
            if entry.effective_to and entry.effective_to < as_of and "RUBRIC_VERSION_SUPERSEDED" not in codes:
                codes.append("RUBRIC_VERSION_EXPIRED")
        if entry.module_id and not is_missing(module_id) and str(module_id) != str(entry.module_id):
            codes.append("RUBRIC_MODULE_MISMATCH")
        if is_missing(reviewer_role):
            codes.append("RUBRIC_REVIEWER_REQUIREMENT_MISSING")
        elif entry.reviewer_roles and str(reviewer_role) not in entry.reviewer_roles:
            codes.append("RUBRIC_REVIEWER_ROLE_NOT_PERMITTED")
        return codes

    def resolve_for_assessment(self, module_id: Any, assessed_at: Any) -> dict[str, Any]:
        """
        Trace a historical assessment (DS17 carries only module_id + assessed_at, no rubric id/version) to the
        approved rubric that was in force for that module on the assessment date.

        This is an INFERENCE from registry effective windows, labelled as such; it is never written back into
        the DS17 record. If no approved rubric was in force, or several were, the answer says so instead of guessing.
        """
        day = _to_date(assessed_at)
        if day is None:
            return {"status": "INVALID_ASSESSMENT_DATE", "inferred": False}
        candidates = [e for e in self.entries if e.module_id and str(e.module_id) == str(module_id)]
        if not candidates:
            return {"status": "NO_RUBRIC_FOR_MODULE", "inferred": False}
        in_force = [
            e for e in candidates
            if e.status == APPROVED_STATUS and e.dates_valid and e.effective_from and e.effective_from <= day
            and (e.effective_to is None or day <= e.effective_to)
        ]
        if len(in_force) == 1:
            return {"status": "LINKED_INFERRED_UNIQUE", "inferred": True, "rubric_id": in_force[0].rubric_id,
                    "rubric_version": in_force[0].rubric_version,
                    "basis": "module_id + assessed_at within registry effective window"}
        if len(in_force) > 1:
            return {"status": "AMBIGUOUS_MULTIPLE_RUBRICS_IN_FORCE", "inferred": False,
                    "candidates": sorted(f"{e.rubric_id}@{e.rubric_version}" for e in in_force)}
        earliest = min((e.effective_from for e in candidates if e.effective_from), default=None)
        return {"status": "NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE", "inferred": False,
                "earliest_registered_effective_from": earliest.isoformat() if earliest else None}


def assess_assessment_traceability(
    assessments: Iterable[Mapping[str, Any]], registry: Optional[RubricRegistry]
) -> dict[str, Any]:
    """Run-level report on how many DS17 assessments can be traced to a rubric version (no record is modified)."""
    counts: dict[str, int] = {}
    total = 0
    for payload in assessments:
        total += 1
        status = ("RUBRIC_REGISTRY_UNAVAILABLE" if registry is None
                  else registry.resolve_for_assessment(payload.get("module_id"), payload.get("assessed_at"))["status"])
        counts[status] = counts.get(status, 0) + 1
    traceable = counts.get("LINKED_INFERRED_UNIQUE", 0)
    return {"assessments": total, "traceable_by_inference": traceable, "untraceable": total - traceable,
            "by_status": counts,
            "note": "DS17 has no rubric_id/rubric_version; links are inferred from effective windows, never fabricated."}
