"""
Cross-record contradictory-feedback detection (deterministic, provenance-preserving).

Design rules
------------
* Deterministic: only explicit numeric ratings, rating-scale gaps and a closed list of
  recommendation markers are used. No ML, no free-text interpretation beyond those markers.
* Never auto-resolves: a conflict is surfaced for human review; neither reviewer's view is
  chosen, no record is altered, and no employee is rejected.
* Provenance: findings reference record_id / source_id / author_role / rating only
  (never free-text notes), so the human-review queue is privacy-safe.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from src.data_ingestion.storage.validation_contract import BronzeRecord
from src.data_ingestion.utils.audit_logger import utc_now_iso

FEEDBACK_SOURCES = ("DS05", "DS07", "DS08")
RATING_GAP_THRESHOLD = 2.0  # on the 0-5 rating scale
HIGH_RATING, LOW_RATING = 4.0, 2.0

NEGATIVE_MARKERS = (
    r"do[_\s-]?not[_\s-]?hire", r"no[_\s-]?hire", r"not\s+recommended", r"do\s+not\s+recommend",
    r"reject(?:ed)?\b", r"do[_\s-]?not[_\s-]?promote", r"not\s+ready\s+for\s+promotion",
    r"unsuitable", r"serious\s+performance\s+concerns?",
)
POSITIVE_MARKERS = (
    r"strongly\s+recommend(?:ed)?", r"strong[_\s-]hire", r"recommend(?:ed)?\s+(?:for\s+)?hire",
    r"exceeds\s+expectations", r"outstanding", r"ready\s+for\s+promotion", r"top\s+performer", r"exceptional",
)
_NEG_RE = re.compile("|".join(NEGATIVE_MARKERS), re.I)
_POS_RE = re.compile("|".join(POSITIVE_MARKERS), re.I)
_TEXT_FIELDS = ("raw_notes", "reviewer_comments", "positives", "improvement_areas", "development_gaps")


@dataclass(frozen=True)
class FeedbackEvidence:
    record_id: str
    source_id: str
    employee_id: str
    author_role: str
    rating: Optional[float]
    sentiment: str  # POSITIVE / NEGATIVE / MIXED / NEUTRAL (marker based)
    competency_ratings: dict[str, float] = field(default_factory=dict)
    bronze_record_id: str = ""
    original_source_ref: str = ""
    payload_hash_sha256: str = ""
    explicit_contradiction: bool = False

    def provenance(self) -> dict[str, Any]:
        """Source provenance only: ids, source file reference, reviewer role, rating and payload hash (no free text)."""
        return {"record_id": self.record_id, "source_id": self.source_id,
                "bronze_record_id": self.bronze_record_id, "original_source_ref": self.original_source_ref,
                "payload_hash_sha256": self.payload_hash_sha256,
                "author_role": self.author_role, "rating": self.rating}


@dataclass
class ConflictFinding:
    rule: str
    employee_id: str
    records: list[dict[str, Any]]
    requires_human_review: bool = True
    auto_resolution: str = "NONE"  # a conflict is never silently resolved

    def code(self) -> str:
        return f"REVIEW_REQUIRED:FEEDBACK_CONFLICT:{self.rule}"

    def review_id(self) -> str:
        """Stable across runs: same rule + employee + records => same review item."""
        key = json.dumps([self.rule, self.employee_id, sorted(r["record_id"] for r in self.records)])
        return "REV-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    def evidence_fingerprint(self) -> str:
        """Changes if any involved record's content changes, which re-opens a previously decided item."""
        key = json.dumps(sorted((r["record_id"], r.get("payload_hash_sha256", "")) for r in self.records))
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def explicit_contradiction(payload: Dict[str, Any], rating: Optional[float]) -> bool:
    """The original explicit rule: a CONTRADICTION marker, or DO_NOT_HIRE alongside a rating >= 4."""
    upper = " ".join(str(payload.get(k, "")) for k in ("raw_notes", "reviewer_comments", "positives",
                                                       "improvement_areas")).upper()
    return "CONTRADICTION" in upper or ("DO_NOT_HIRE" in upper and rating is not None and rating >= 4)


def _text_of(payload: Dict[str, Any]) -> str:
    parts: list[str] = []
    for key in _TEXT_FIELDS:
        value = payload.get(key)
        if isinstance(value, list):
            parts.extend(str(v) for v in value)
        elif value is not None:
            parts.append(str(value))
    return " ".join(parts)


def _sentiment(text: str) -> str:
    # "not recommended" / "do not recommend" must not also count as a positive "recommend".
    neg = bool(_NEG_RE.search(text))
    pos = bool(_POS_RE.search(_NEG_RE.sub(" ", text)))
    if neg and pos:
        return "MIXED"
    return "NEGATIVE" if neg else ("POSITIVE" if pos else "NEUTRAL")


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= 5 else None


def extract_evidence(record: BronzeRecord) -> Optional[FeedbackEvidence]:
    if record.source_id not in FEEDBACK_SOURCES or not isinstance(record.payload, dict) or not record.employee_id:
        return None
    payload = record.payload
    rating_key = "appraisal_rating" if record.source_id == "DS07" else "overall_rating"
    competencies: dict[str, float] = {}
    raw_comp = payload.get("competency_ratings")
    if isinstance(raw_comp, dict):
        for name, value in raw_comp.items():
            number = _to_float(value)
            if number is not None:
                competencies[str(name).strip().lower()] = number
    author = payload.get("author_role") or ("REPORTING_MANAGER" if record.source_id == "DS07" else "UNKNOWN")
    return FeedbackEvidence(
        record_id=record.record_id, source_id=record.source_id, employee_id=str(record.employee_id),
        author_role=str(author), rating=_to_float(payload.get(rating_key)),
        sentiment=_sentiment(_text_of(payload)), competency_ratings=competencies,
        bronze_record_id=record.bronze_record_id, original_source_ref=record.original_source_ref,
        payload_hash_sha256=record.payload_hash_sha256,
        explicit_contradiction=explicit_contradiction(payload, _to_float(payload.get(rating_key))),
    )


def _reviewer_key(evidence: FeedbackEvidence) -> tuple[str, str]:
    return (evidence.source_id, evidence.author_role)


def detect_feedback_conflicts(
    records: Iterable[BronzeRecord],
    rating_gap_threshold: float = RATING_GAP_THRESHOLD,
) -> dict[str, list[ConflictFinding]]:
    """
    Return {record_id: [findings]} for every feedback record involved in a conflict.

    Rules
      RATING_VS_TEXT      high rating with a negative recommendation (or low rating with a strongly
                          positive one) inside one record.
      RATING_GAP          two different reviewers/sources rate the same employee >= threshold apart.
      COMPETENCY_GAP      two reviewers rate the same competency >= threshold apart.
      RECOMMENDATION_CLASH one record carries a negative recommendation while another independent
                          reviewer's record carries a strongly positive one.
    """
    by_employee: dict[str, list[FeedbackEvidence]] = defaultdict(list)
    for record in records:
        evidence = extract_evidence(record)
        if evidence is not None:
            by_employee[evidence.employee_id].append(evidence)

    findings: dict[str, list[ConflictFinding]] = defaultdict(list)

    def register(finding: ConflictFinding) -> None:
        for item in finding.records:
            existing = findings[item["record_id"]]
            if not any(f.rule == finding.rule and f.records == finding.records for f in existing):
                existing.append(finding)

    for employee_id, items in by_employee.items():
        items = sorted(items, key=lambda e: (e.source_id, e.record_id))
        for ev in items:
            if ev.explicit_contradiction:
                # The gate quarantines this record; the conflict must still reach a human with provenance.
                register(ConflictFinding("EXPLICIT_CONTRADICTION", employee_id, [ev.provenance()]))
            if ev.rating is not None and (
                (ev.rating >= HIGH_RATING and ev.sentiment in ("NEGATIVE", "MIXED"))
                or (ev.rating <= LOW_RATING and ev.sentiment in ("POSITIVE", "MIXED"))
            ):
                register(ConflictFinding("RATING_VS_TEXT", employee_id, [ev.provenance()]))

        for i, first in enumerate(items):
            for second in items[i + 1:]:
                # Ratings from the same reviewer role/source over time are legitimate change, not conflict.
                if _reviewer_key(first) == _reviewer_key(second):
                    continue
                pair = [first.provenance(), second.provenance()]
                if (first.rating is not None and second.rating is not None
                        and abs(first.rating - second.rating) >= rating_gap_threshold):
                    register(ConflictFinding("RATING_GAP", employee_id, pair))
                shared = set(first.competency_ratings) & set(second.competency_ratings)
                if any(abs(first.competency_ratings[c] - second.competency_ratings[c]) >= rating_gap_threshold
                       for c in shared):
                    register(ConflictFinding("COMPETENCY_GAP", employee_id, pair))
                if {first.sentiment, second.sentiment} == {"POSITIVE", "NEGATIVE"}:
                    register(ConflictFinding("RECOMMENDATION_CLASH", employee_id, pair))
    return dict(findings)


REVIEW_DECISIONS = ("ESCALATE_TO_HR", "RECONCILED_NO_ACTION", "CORRECTION_REQUESTED")


class ReviewQueue:
    """
    Human-review queue + decision ledger for unresolved feedback conflicts (privacy-safe, provenance-carrying).

    * ``enqueue`` is idempotent per (review_id, evidence fingerprint): re-running a pipeline does not duplicate items,
      and an item is re-opened only if the underlying records changed.
    * ``decide`` records an explicit, authorised human decision; it never edits or deletes feedback evidence and
      never rejects the employee. Items stay PENDING_HUMAN_REVIEW until a decision is recorded.
    """

    def __init__(self, queue_path: Path, decisions_path: Optional[Path] = None) -> None:
        self.queue_path = Path(queue_path)
        self.decisions_path = Path(decisions_path) if decisions_path else self.queue_path.with_name(
            "human_review_decisions.jsonl")

    @staticmethod
    def _read(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _decided(self) -> dict[tuple[str, str], dict[str, Any]]:
        return {(d["review_id"], d["evidence_fingerprint"]): d for d in self._read(self.decisions_path)}

    def enqueue(self, conflicts: dict[str, list[ConflictFinding]], run_id: str, dataset_version: str) -> int:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        known = {(i["review_id"], i["evidence_fingerprint"]) for i in self._read(self.queue_path)}
        count = 0
        with self.queue_path.open("a", encoding="utf-8") as stream:
            for findings in conflicts.values():
                for finding in findings:
                    key = (finding.review_id(), finding.evidence_fingerprint())
                    if key in known:
                        continue
                    known.add(key)
                    stream.write(json.dumps({
                        "queued_at": utc_now_iso(), "review_id": key[0], "evidence_fingerprint": key[1],
                        "run_id": run_id, "dataset_version": dataset_version,
                        "review_type": "FEEDBACK_CONFLICT", "rule": finding.rule,
                        "employee_id": finding.employee_id, "records": finding.records,
                        "decision_required": True, "allowed_decisions": list(REVIEW_DECISIONS),
                        "auto_resolution": finding.auto_resolution, "status": "PENDING_HUMAN_REVIEW",
                    }, ensure_ascii=False) + "\n")
                    count += 1
        return count

    def items(self) -> list[dict[str, Any]]:
        """All queue items with their current status (PENDING_HUMAN_REVIEW or DECIDED)."""
        decided = self._decided()
        out = []
        for item in self._read(self.queue_path):
            decision = decided.get((item["review_id"], item["evidence_fingerprint"]))
            out.append({**item, "status": "DECIDED" if decision else "PENDING_HUMAN_REVIEW",
                        "decision": decision["decision"] if decision else None})
        return out

    def pending(self) -> list[dict[str, Any]]:
        return [i for i in self.items() if i["status"] == "PENDING_HUMAN_REVIEW"]

    def pending_employee_ids(self) -> set[str]:
        return {i["employee_id"] for i in self.pending()}

    def decide(self, identity: Any, review_id: str, decision: str, rationale: str) -> dict[str, Any]:
        from src.data_governance.access_control import AccessRequest, authorize
        from src.data_governance.audit import safe_ref
        from src.data_governance.privacy import redact_text
        from src.data_governance.secure_access import AccessDenied

        role = getattr(identity, "role", "") or ""
        actor = getattr(identity, "actor_id", "") or ""
        if not (role.strip() and actor.strip() and authorize(
                AccessRequest(role=role, resource="feedback_review", actor_employee_id=actor))):
            raise AccessDenied("Access denied for resource 'feedback_review'.")
        if decision not in REVIEW_DECISIONS:
            raise ValueError(f"decision must be one of {REVIEW_DECISIONS}")
        if not rationale or not rationale.strip():
            raise ValueError("A rationale is required for an auditable review decision.")
        target = next((i for i in self.pending() if i["review_id"] == review_id), None)
        if target is None:
            raise LookupError("No pending review item with that id.")
        entry = {"decided_at": utc_now_iso(), "review_id": review_id,
                 "evidence_fingerprint": target["evidence_fingerprint"], "decision": decision,
                 "decided_by_ref": safe_ref(actor), "rationale": redact_text(rationale.strip()),
                 "records": [{k: r[k] for k in ("record_id", "source_id", "bronze_record_id")} for r in target["records"]]}
        self.decisions_path.parent.mkdir(parents=True, exist_ok=True)
        with self.decisions_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry


def write_review_queue(
    path: Path,
    conflicts: dict[str, list[ConflictFinding]],
    run_id: str,
    dataset_version: str,
) -> int:
    """Queue every distinct unresolved conflict for human review; returns the number of NEW items written."""
    return ReviewQueue(path).enqueue(conflicts, run_id, dataset_version)
