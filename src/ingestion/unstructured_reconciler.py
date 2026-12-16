"""
Unstructured Document Parser & Reconciliation Engine.

Parses Week-1 unsaid expectations (DS06), mentor feedback (DS10), PoC/assignment briefs (DS11),
tech-stack shifts (DS12), meeting transcripts (DS24), KT documents (DS25), meeting notes (DS26),
and technical guides (DS27); reconciles them against formal JDs (DS03) while retaining original
document references and flagging undocumented/conflicting items for authorized review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from src.utils.audit_logger import utc_now_iso

SKILL_KEYWORD_MAP: Dict[str, str] = {
    "ml": "ML",
    "machine learning": "ML",
    "dvc": "DVC Model Registry",
    "drift": "Model Drift Monitoring",
    "git": "Git",
    "commit-lint": "Git",
    "docker": "Docker",
    "docker compose": "Docker",
    "gpu sandbox": "Docker",
    "tuesday": "Stakeholder Communication",
    "triage": "Agile Triage",
    "confluence": "Technical Documentation",
    "system design": "System Design",
    "rfc": "System Design",
    "leadership": "Leadership",
    "cloud": "Cloud",
    "multi-region": "Cloud",
    "python": "Python",
    "fastapi": "FastAPI",
    "langchain": "LangChain",
    "lcel": "LangChain",
    "rag": "LangChain",
    "gcp": "GCP",
    "vertex ai": "GCP",
    "cloud run": "GCP",
    "pii": "Prompt Guardrails",
}


@dataclass
class ReconciliationItem:
    reconciliation_id: str
    employee_id: str
    source_id: str
    source_doc_id: str
    source_doc_type: str
    original_source_ref: str
    formal_reference_id: str
    extracted_requirement: str
    inferred_skills: List[str]
    reconciliation_status: str
    review_required: int
    reconciled_at: str
    dataset_version: str


def extract_skills_from_text(text: str) -> List[str]:
    lowered = text.lower()
    found: List[str] = []
    for phrase, skill in SKILL_KEYWORD_MAP.items():
        if re.search(rf"\b{re.escape(phrase)}\b", lowered) or phrase in lowered:
            if skill not in found:
                found.append(skill)
    return found


class UnstructuredReconciler:
    """Reconciles unstructured docs & stack shifts against formal JDs without silently overwriting them."""

    def reconcile(
        self,
        employees: Dict[str, Dict[str, Any]],
        jds: Dict[Tuple[str, str], Dict[str, Any]],
        unstructured_docs: List[Dict[str, Any]],
        tech_stack_shifts: List[Dict[str, Any]],
        dataset_version: str,
    ) -> List[ReconciliationItem]:
        reconciled_at = utc_now_iso()
        items: List[ReconciliationItem] = []
        seq = 1

        def get_jd_skills(emp_id: str) -> Tuple[str, set[str]]:
            emp = employees.get(emp_id, {})
            jd_id = emp.get("target_role_id") or emp.get("current_role_id") or "UNSPECIFIED_JD"
            matching_jds = [
                jd for (jid, _ver), jd in jds.items()
                if jid == jd_id and jd.get("is_active", True)
            ]
            if not matching_jds:
                return jd_id, set()
            jd = matching_jds[-1]
            return f"{jd['jd_id']}@{jd['jd_version']}", set(jd.get("required_skills", []))

        # 1. Reconcile DS06, DS10, DS11, DS24, DS25, DS26, DS27 unstructured documents
        for doc in unstructured_docs:
            sid = doc["source_id"]
            if sid == "DS02":  # Resumes are baseline employee profiles, not unsaid/assignment deltas
                continue
            emp_id = doc.get("employee_id")
            if not emp_id or emp_id not in employees:
                continue

            jd_ref, jd_skills = get_jd_skills(emp_id)
            formal_ref = doc.get("formal_ref") or jd_ref
            inferred = extract_skills_from_text(doc.get("raw_content", ""))
            if not inferred:
                continue

            if sid in ("DS11", "DS25", "DS27") or employees[emp_id].get("scenario_type") == "POC_SHIFT":
                status = "WORKSTACK_DELTA"
            elif all(sk in jd_skills for sk in inferred):
                status = "ALIGNED_WITH_JD"
            else:
                status = "UNDOCUMENTED_UNSAID_GAP"

            items.append(
                ReconciliationItem(
                    reconciliation_id=f"REC-{dataset_version}-{seq:04d}",
                    employee_id=emp_id,
                    source_id=sid,
                    source_doc_id=doc["doc_id"],
                    source_doc_type=doc["doc_type"],
                    original_source_ref=doc["original_source_ref"],
                    formal_reference_id=formal_ref,
                    extracted_requirement=f"{doc['title']}: {doc['raw_content'][:220]}",
                    inferred_skills=inferred,
                    reconciliation_status=status,
                    review_required=0 if status == "ALIGNED_WITH_JD" else 1,
                    reconciled_at=reconciled_at,
                    dataset_version=dataset_version,
                )
            )
            seq += 1

        # 2. Reconcile DS12 Tech Stack Shifts against current stack
        for shift in tech_stack_shifts:
            emp_id = shift.get("employee_id")
            if not emp_id or emp_id not in employees:
                continue
            jd_ref, _ = get_jd_skills(emp_id)
            current_stack = set(shift.get("current_stack", []))
            target_stack = list(shift.get("target_stack", []))
            delta = [s for s in target_stack if s not in current_stack]
            if delta:
                items.append(
                    ReconciliationItem(
                        reconciliation_id=f"REC-{dataset_version}-{seq:04d}",
                        employee_id=emp_id,
                        source_id="DS12",
                        source_doc_id=shift["stack_assignment_id"],
                        source_doc_type="TECH_STACK_SHIFT",
                        original_source_ref=shift.get("_original_source_ref", "DS12_tech_stack_shifts.json"),
                        formal_reference_id=jd_ref,
                        extracted_requirement=f"Assignment '{shift['assignment_name']}' stack delta {delta} vs current {sorted(current_stack)}",
                        inferred_skills=delta,
                        reconciliation_status="WORKSTACK_DELTA",
                        review_required=1,
                        reconciled_at=reconciled_at,
                        dataset_version=dataset_version,
                    )
                )
                seq += 1

        return items
