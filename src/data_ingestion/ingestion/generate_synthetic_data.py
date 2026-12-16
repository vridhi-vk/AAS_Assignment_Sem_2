"""
Shared Synthetic Dataset Generator for Member 2 & Member 3 (DS01..DS27).

Generates all 27 enterprise source feeds in `data/raw_sources/` using the exact
CSV, JSON, and TXT formats defined in `schemas/source_contracts.json`, covering:
  - EMP101: Onboarding   | New hire -> AI Engineer       | Python, SQL -> ML, Git, Docker                 | 6 hrs | Pass
  - EMP102: Promotion    | Software Eng -> Senior Eng    | Python, SQL, REST APIs -> System Design, Cloud | 8 hrs | Pass
  - EMP103: PoC shift    | .NET Dev -> GenAI PoC         | C#, .NET, SQL -> Python, LangChain, GCP        | 6 hrs | Pass
  - EMP104: Onboarding, malformed test record | Developer -> AI Engineer | Incomplete, no JD version, PII | None  | Quarantine
  - Historical cohort (EMP201, EMP202) for OLAP shift/leave fairness & point-in-time analytics
  - corrupt_feed_sample.json for DLQ error-handling demonstration
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd


def _write_csv(path: Path, rows: List[Dict[str, Any]]) -> Path:
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8")
    return path


def _write_json(path: Path, data: Any) -> Path:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _write_txt_docs(path: Path, docs: List[Dict[str, str]]) -> Path:
    blocks = []
    for d in docs:
        blocks.append(
            f"=== DOC_ID: {d['doc_id']} | EMPLOYEE_ID: {d['employee_id']} | TITLE: {d['title']} | "
            f"FORMAL_REF: {d['formal_ref']} | VERSION: {d['source_version']} | TIMESTAMP: {d['event_timestamp']} ===\n"
            f"{d['content']}\n"
        )
    path.write_text("\n".join(blocks), encoding="utf-8")
    return path


def write_synthetic_dataset(output_dir: Path) -> Dict[str, Path]:
    """Write all 27 DS01..DS27 synthetic files plus corrupt_feed_sample.json."""
    output_dir.mkdir(parents=True, exist_ok=True)
    for old in output_dir.glob("*"):
        if old.is_file():
            old.unlink()

    written: Dict[str, Path] = {}

    # DS01: Employee master profile (CSV, HR)
    written["DS01"] = _write_csv(
        output_dir / "DS01_employee_master_profile.csv",
        [
            {
                "record_id": "REC-DS01-EMP101",
                "employee_id": "EMP101",
                "display_name": "Ananya Verma",
                "scenario_type": "ONBOARDING",
                "current_role": "New hire",
                "target_role": "AI Engineer",
                "current_role_id": "JD-NEW-HIRE",
                "target_role_id": "JD-AI-ENG",
                "existing_skills": "Python|SQL",
                "required_skills": "ML|Git|Docker",
                "weekly_learning_hours": 6.0,
                "department": "Applied AI Engineering",
                "shift_pattern": "DAY_GENERAL",
                "hire_date": "2026-11-24",
                "manager_id": "MGR-501",
                "source_version": "v2.0",
                "event_timestamp": "2026-11-24T09:00:00Z",
            },
            {
                "record_id": "REC-DS01-EMP102",
                "employee_id": "EMP102",
                "display_name": "Rohan Kulkarni",
                "scenario_type": "PROMOTION",
                "current_role": "Software Engineer",
                "target_role": "Senior Engineer",
                "current_role_id": "JD-SWE-L2",
                "target_role_id": "JD-SR-ENG",
                "existing_skills": "Python|SQL|REST APIs",
                "required_skills": "System Design|Leadership|Cloud",
                "weekly_learning_hours": 8.0,
                "department": "Core Platform Engineering",
                "shift_pattern": "DAY_GENERAL",
                "hire_date": "2022-06-15",
                "manager_id": "MGR-502",
                "source_version": "v2.0",
                "event_timestamp": "2026-11-20T09:00:00Z",
            },
            {
                "record_id": "REC-DS01-EMP103",
                "employee_id": "EMP103",
                "display_name": "Meera Nair",
                "scenario_type": "POC_SHIFT",
                "current_role": ".NET Developer",
                "target_role": "GenAI PoC",
                "current_role_id": "JD-DOTNET-DEV",
                "target_role_id": "POC-GENAI-01",
                "existing_skills": "C#|.NET|SQL",
                "required_skills": "Python|LangChain|GCP",
                "weekly_learning_hours": 6.0,
                "department": "Digital Commerce",
                "shift_pattern": "DAY_GENERAL",
                "hire_date": "2023-03-10",
                "manager_id": "MGR-503",
                "source_version": "v2.0",
                "event_timestamp": "2026-12-01T09:00:00Z",
            },
            {
                "record_id": "REC-DS01-EMP104",
                "employee_id": "EMP104",
                "display_name": "Vikram Malformed",
                # Case 4 is an ONBOARDING profile with defects (missing JD version and capacity, exposed PII,
                # contradictory interview feedback); "malformed" describes the test, not a journey type.
                "scenario_type": "ONBOARDING",
                "current_role": "Developer",
                "target_role": "AI Engineer",
                "current_role_id": "JD-DEV-LEGACY",
                "target_role_id": "JD-AI-ENG",
                "existing_skills": "Incomplete",
                "required_skills": "",
                "weekly_learning_hours": None,
                "department": "Applied AI Engineering",
                "shift_pattern": "DAY_GENERAL",
                "hire_date": "2026-12-01",
                "manager_id": "MGR-501",
                "source_version": "",
                "event_timestamp": "2026-12-01T09:00:00Z",
            },
            {
                "record_id": "REC-DS01-EMP201",
                "employee_id": "EMP201",
                "display_name": "Siddharth Rao",
                "scenario_type": "HISTORICAL",
                "current_role": "SRE Engineer",
                "target_role": "AI Engineer",
                "current_role_id": "JD-SWE-L2",
                "target_role_id": "JD-AI-ENG",
                "existing_skills": "Python|SQL|Docker",
                "required_skills": "ML|Git|Docker",
                "weekly_learning_hours": 5.0,
                "department": "Applied AI Engineering",
                "shift_pattern": "ROTATIONAL_NIGHT",
                "hire_date": "2025-07-01",
                "manager_id": "MGR-501",
                "source_version": "v1.5",
                "event_timestamp": "2025-07-01T09:00:00Z",
            },
            {
                "record_id": "REC-DS01-EMP202",
                "employee_id": "EMP202",
                "display_name": "Priya Menon",
                "scenario_type": "HISTORICAL",
                "current_role": "Software Engineer",
                "target_role": "Senior Engineer",
                "current_role_id": "JD-SWE-L2",
                "target_role_id": "JD-SR-ENG",
                "existing_skills": "Python|SQL|REST APIs",
                "required_skills": "System Design|Leadership|Cloud",
                "weekly_learning_hours": 6.0,
                "department": "Core Platform Engineering",
                "shift_pattern": "DAY_GENERAL",
                "hire_date": "2021-10-15",
                "manager_id": "MGR-502",
                "source_version": "v1.5",
                "event_timestamp": "2025-08-01T09:00:00Z",
            },
        ],
    )

    # DS02: Employee resume (TXT, Employee/HR)
    written["DS02"] = _write_txt_docs(
        output_dir / "DS02_employee_resumes.txt",
        [
            {
                "doc_id": "RES-EMP101",
                "employee_id": "EMP101",
                "title": "Resume - Ananya Verma (New Hire)",
                "formal_ref": "JD-AI-ENG@v2.0",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-10T10:00:00Z",
                "content": "B.Tech CS graduate and junior developer with 1.5 years Python scripting and SQL reporting experience. Familiar with Pandas data cleaning; limited ML model deployment, Git branching workflows, or Docker containerization.",
            },
            {
                "doc_id": "RES-EMP102",
                "employee_id": "EMP102",
                "title": "Profile Summary - Rohan Kulkarni (Software Engineer)",
                "formal_ref": "JD-SR-ENG@v2.0",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-15T10:00:00Z",
                "content": "Software Engineer with 4.5 years building Python microservices, SQL schemas, and REST APIs. Seeking promotion to Senior Engineer; needs deeper distributed System Design, Cloud architecture, and cross-squad Leadership.",
            },
            {
                "doc_id": "RES-EMP103",
                "employee_id": "EMP103",
                "title": "Profile Summary - Meera Nair (.NET Developer)",
                "formal_ref": "POC-GENAI-01@v1.0",
                "source_version": "v1.0",
                "event_timestamp": "2026-12-01T10:00:00Z",
                "content": "5 years developing enterprise C#/.NET Core billing APIs and SQL Server stored procedures. Temporarily assigned to GenAI PoC requiring Python, LangChain, and GCP Vertex AI.",
            },
            {
                "doc_id": "RES-EMP104",
                "employee_id": "EMP104",
                "title": "Resume - Vikram Malformed (Unmasked PII & Incomplete)",
                "formal_ref": "JD-AI-ENG@MISSING",
                "source_version": "v0.0",
                "event_timestamp": "2026-12-01T10:00:00Z",
                "content": "Contact: +91-9876543210, vikram.personal@gmail.com, Aadhaar 4829 1940 7712, PAN ABCDE1234F. Incomplete skill list.",
            },
        ],
    )

    # DS03: Job descriptions (JSON, HR/Manager)
    written["DS03"] = _write_json(
        output_dir / "DS03_job_descriptions.json",
        [
            {
                "record_id": "REC-DS03-AI-ENG",
                "jd_id": "JD-AI-ENG",
                "jd_version": "v2.0",
                "role_title": "AI Engineer",
                "role_level": "L2",
                "department": "Applied AI Engineering",
                "is_active": True,
                "required_skills": ["ML", "Git", "Docker", "Python", "SQL"],
                "responsibilities": [
                    "Build and containerize ML inference services with Docker and Git CI workflows.",
                    "Maintain reproducible Python/SQL feature and model pipelines.",
                ],
                "effective_from": "2026-01-01",
                "event_timestamp": "2026-01-01T00:00:00Z",
            },
            {
                "record_id": "REC-DS03-SR-ENG",
                "jd_id": "JD-SR-ENG",
                "jd_version": "v2.0",
                "role_title": "Senior Engineer",
                "role_level": "L3",
                "department": "Core Platform Engineering",
                "is_active": True,
                "required_skills": ["System Design", "Leadership", "Cloud", "Python", "SQL", "REST APIs"],
                "responsibilities": [
                    "Architect scalable cloud systems and lead architecture RFC reviews.",
                    "Mentor junior engineers and drive cross-team technical alignment.",
                ],
                "effective_from": "2026-02-01",
                "event_timestamp": "2026-02-01T00:00:00Z",
            },
            {
                # Current role of the promotion candidate (Case 2 compares current vs target JD).
                "record_id": "REC-DS03-SWE-L2",
                "jd_id": "JD-SWE-L2",
                "jd_version": "v2.0",
                "role_title": "Software Engineer",
                "role_level": "L2",
                "department": "Core Platform Engineering",
                "is_active": True,
                "required_skills": ["Python", "SQL", "REST APIs"],
                "responsibilities": ["Build and maintain Python REST services and SQL data access for platform squads."],
                "effective_from": "2025-01-01",
                "event_timestamp": "2025-01-01T00:00:00Z",
            },
            {
                "record_id": "REC-DS03-DOTNET",
                "jd_id": "JD-DOTNET-DEV",
                "jd_version": "v1.5",
                "role_title": ".NET Developer",
                "role_level": "L2",
                "department": "Digital Commerce",
                "is_active": True,
                "required_skills": ["C#", ".NET", "SQL"],
                "responsibilities": ["Maintain .NET Core REST and SQL backend services."],
                "effective_from": "2025-03-01",
                "event_timestamp": "2025-03-01T00:00:00Z",
            },
            {
                "record_id": "REC-DS03-LEGACY",
                "jd_id": "JD-DEV-LEGACY",
                "jd_version": "v0.9",
                "role_title": "Developer (Deprecated)",
                "role_level": "L1",
                "department": "Applied AI Engineering",
                "is_active": False,
                "required_skills": ["Python"],
                "responsibilities": ["Deprecated legacy role specification."],
                "effective_from": "2022-01-01",
                "event_timestamp": "2022-01-01T00:00:00Z",
            },
        ],
    )

    # DS04: Competency matrix (CSV, L&D)
    written["DS04"] = _write_csv(
        output_dir / "DS04_competency_matrix.csv",
        [
            {"record_id": "MAT-001", "matrix_id": "MAT-AI-ML", "jd_id": "JD-AI-ENG", "jd_version": "v2.0", "competency_name": "ML", "required_level": 3, "weight": 0.40, "source_version": "v2.0", "event_timestamp": "2026-01-01T00:00:00Z"},
            {"record_id": "MAT-002", "matrix_id": "MAT-AI-GIT", "jd_id": "JD-AI-ENG", "jd_version": "v2.0", "competency_name": "Git", "required_level": 3, "weight": 0.25, "source_version": "v2.0", "event_timestamp": "2026-01-01T00:00:00Z"},
            {"record_id": "MAT-003", "matrix_id": "MAT-AI-DCK", "jd_id": "JD-AI-ENG", "jd_version": "v2.0", "competency_name": "Docker", "required_level": 3, "weight": 0.35, "source_version": "v2.0", "event_timestamp": "2026-01-01T00:00:00Z"},
            {"record_id": "MAT-004", "matrix_id": "MAT-SR-SYS", "jd_id": "JD-SR-ENG", "jd_version": "v2.0", "competency_name": "System Design", "required_level": 4, "weight": 0.40, "source_version": "v2.0", "event_timestamp": "2026-02-01T00:00:00Z"},
            {"record_id": "MAT-005", "matrix_id": "MAT-SR-LDR", "jd_id": "JD-SR-ENG", "jd_version": "v2.0", "competency_name": "Leadership", "required_level": 4, "weight": 0.30, "source_version": "v2.0", "event_timestamp": "2026-02-01T00:00:00Z"},
            {"record_id": "MAT-006", "matrix_id": "MAT-SR-CLD", "jd_id": "JD-SR-ENG", "jd_version": "v2.0", "competency_name": "Cloud", "required_level": 4, "weight": 0.30, "source_version": "v2.0", "event_timestamp": "2026-02-01T00:00:00Z"},
        ],
    )

    # DS05: Interview feedback (JSON, Hiring Manager)
    written["DS05"] = _write_json(
        output_dir / "DS05_interview_feedback.json",
        [
            {
                "record_id": "FB-INT-EMP101",
                "employee_id": "EMP101",
                "feedback_type": "INTERVIEW",
                "author_role": "HIRING_MANAGER",
                "visibility_scope": "HR_RESTRICTED",
                "overall_rating": 4.2,
                "positives": ["Strong Python scripting", "Solid SQL query tuning"],
                "improvement_areas": ["Needs ML model evaluation practice", "Needs Docker multi-stage builds and Git rebase workflows"],
                "raw_notes": "Great potential for AI Engineer onboarding. Assign ML, Git, and Docker ramp-up modules.",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-12T15:00:00Z",
            },
            {
                "record_id": "FB-INT-EMP104",
                "employee_id": "EMP104",
                "feedback_type": "INTERVIEW",
                "author_role": "HIRING_MANAGER",
                "visibility_scope": "HR_RESTRICTED",
                "overall_rating": 4.9,
                "positives": ["Score 4.9 entered"],
                "improvement_areas": ["DO_NOT_HIRE: incomplete verification and exposed PII vikram.personal@gmail.com"],
                "raw_notes": "CONTRADICTION: Rating 4.9 conflicts with DO_NOT_HIRE and missing fields.",
                "source_version": "v1.0",
                "event_timestamp": "2026-12-01T11:00:00Z",
            },
        ],
    )

    # DS06: Week-1 unsaid expectations (TXT, Reporting Manager)
    written["DS06"] = _write_txt_docs(
        output_dir / "DS06_week1_unsaid_expectations.txt",
        [
            {
                "doc_id": "UNSAID-EMP101",
                "employee_id": "EMP101",
                "title": "Week-1 Manager Check-In Unsaid Expectations",
                "formal_ref": "JD-AI-ENG@v2.0",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-30T17:00:00Z",
                "content": "Formal JD lists ML, Git, Docker, but day-1 squad reality also requires: (1) using internal Docker Compose GPU sandbox with DVC model registry hooks, (2) following squad Git commit-lint & PR checklist before Tuesday 4pm PM triage, and (3) documenting experiment drift metrics in Confluence.",
            }
        ],
    )

    # DS07: Performance appraisals (JSON, Reporting Manager)
    written["DS07"] = _write_json(
        output_dir / "DS07_performance_appraisals.json",
        [
            {
                "record_id": "APR-EMP102-2026H1",
                "employee_id": "EMP102",
                "cycle_name": "FY2026-H1",
                "appraisal_rating": 4.6,
                "promotion_nominated": True,
                "development_gaps": ["Distributed System Design RFC ownership", "Cloud multi-region architecture", "Cross-team technical Leadership"],
                "reviewer_comments": "Consistently exceeds Software Engineer bar on Python/SQL/REST APIs; ready for Senior Engineer promotion track.",
                "source_version": "v1.0",
                "event_timestamp": "2026-06-25T12:00:00Z",
            },
            {
                "record_id": "APR-EMP104-2026H1",
                "employee_id": "EMP104",
                "cycle_name": "FY2026-H1",
                "appraisal_rating": 1.2,
                "promotion_nominated": True,
                "development_gaps": ["Missing appraisal evidence"],
                "reviewer_comments": "Contradictory malformed appraisal record.",
                "source_version": "v1.0",
                "event_timestamp": "2026-06-25T12:00:00Z",
            },
        ],
    )

    # DS08: 360-degree feedback (JSON, HR/Peers)
    written["DS08"] = _write_json(
        output_dir / "DS08_360_feedback.json",
        [
            {
                "record_id": "FB-360-EMP102",
                "employee_id": "EMP102",
                "feedback_type": "FEEDBACK_360",
                "author_role": "PEER",
                "visibility_scope": "MANAGER_AND_LND",
                "overall_rating": 4.4,
                "positives": ["Dependable Python/REST API delivery", "Thorough code reviewer"],
                "improvement_areas": ["Needs more Cloud IaC design leadership", "Present System Design trade-offs to wider org"],
                "raw_notes": "Peers trust Rohan on service code; Senior Engineer promotion needs cloud architecture and leadership visibility.",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-18T14:00:00Z",
            }
        ],
    )

    # DS09: Project delivery history (CSV, Project Manager)
    written["DS09"] = _write_csv(
        output_dir / "DS09_project_delivery_history.csv",
        [
            {"record_id": "DEL-001", "delivery_id": "DEL-EMP102-1", "employee_id": "EMP102", "project_name": "Unified Billing REST Gateway", "role_in_project": "Lead Backend Developer", "tech_stack_used": "Python|SQL|REST APIs", "delivery_outcome": "ON_TIME_ZERO_P1", "completed_date": "2026-09-15", "source_version": "v1.0", "event_timestamp": "2026-09-15T18:00:00Z"},
            {"record_id": "DEL-002", "delivery_id": "DEL-EMP103-1", "employee_id": "EMP103", "project_name": "Checkout Payment Ledger", "role_in_project": ".NET Core Engineer", "tech_stack_used": "C#|.NET|SQL", "delivery_outcome": "ON_TIME", "completed_date": "2026-10-20", "source_version": "v1.0", "event_timestamp": "2026-10-20T18:00:00Z"},
        ],
    )

    # DS10: Mentor feedback (TXT, Mentor)
    written["DS10"] = _write_txt_docs(
        output_dir / "DS10_mentor_feedback.txt",
        [
            {
                "doc_id": "MNT-EMP102",
                "employee_id": "EMP102",
                "title": "Staff Mentor Assessment for Senior Engineer Track",
                "formal_ref": "JD-SR-ENG@v2.0",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-22T11:30:00Z",
                "content": "Mentor observation: Rohan handles API implementation smoothly. Before promotion panel, prioritize Cloud resilience patterns, distributed System Design case studies, and leading sprint architecture reviews.",
            }
        ],
    )

    # DS11: PoC/assignment briefs (TXT, PoC Manager)
    written["DS11"] = _write_txt_docs(
        output_dir / "DS11_poc_assignment_briefs.txt",
        [
            {
                "doc_id": "POC-GENAI-01",
                "employee_id": "EMP103",
                "title": "Merchant Support GenAI PoC Assignment Brief",
                "formal_ref": "JD-DOTNET-DEV@v1.5",
                "source_version": "v1.0",
                "event_timestamp": "2026-12-01T10:30:00Z",
                "content": "Short-notice 4-week PoC: Meera Nair (.NET Developer) transitions temporarily from C#/.NET/SQL services to build a GenAI RAG assistant using Python, LangChain, and GCP Vertex AI before the Jan 4 demo deadline.",
            }
        ],
    )

    # DS12: Current and target technology stack (JSON, Project Manager)
    written["DS12"] = _write_json(
        output_dir / "DS12_tech_stack_shifts.json",
        [
            {
                "record_id": "STK-EMP103",
                "stack_assignment_id": "STK-EMP103-GENAI",
                "employee_id": "EMP103",
                "assignment_name": "GenAI PoC",
                "current_stack": ["C#", ".NET", "SQL"],
                "target_stack": ["Python", "LangChain", "GCP"],
                "ramp_up_urgency": "CRITICAL",
                "target_delivery_date": "2027-01-04",
                "source_version": "v1.0",
                "event_timestamp": "2026-12-01T10:35:00Z",
            }
        ],
    )

    # DS13: Learning module catalogue (CSV, L&D)
    written["DS13"] = _write_csv(
        output_dir / "DS13_learning_module_catalogue.csv",
        [
            {"record_id": "CAT-001", "module_id": "MOD-GIT-101", "module_title": "Production Git Workflows & CI Checks", "catalog_version": "2026.2", "domain": "Software Foundations", "skills_covered": "Git", "estimated_hours": 3.0, "modality": "HANDS_ON_LAB", "target_scenarios": "ONBOARDING", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-002", "module_id": "MOD-DOCKER-102", "module_title": "Docker Containerization & GPU Compose", "catalog_version": "2026.2", "domain": "Cloud & Containers", "skills_covered": "Docker", "estimated_hours": 5.0, "modality": "HANDS_ON_LAB", "target_scenarios": "ONBOARDING", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-003", "module_id": "MOD-ML-103", "module_title": "Applied Machine Learning Pipelines & Drift Evaluation", "catalog_version": "2026.2", "domain": "Applied AI", "skills_covered": "ML", "estimated_hours": 8.0, "modality": "SANDBOX_POC", "target_scenarios": "ONBOARDING", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-004", "module_id": "MOD-CLOUD-201", "module_title": "Cloud Architecture & Multi-Region Reliability", "catalog_version": "2026.2", "domain": "Cloud Engineering", "skills_covered": "Cloud", "estimated_hours": 8.0, "modality": "HANDS_ON_LAB", "target_scenarios": "PROMOTION", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-005", "module_id": "MOD-SYSDES-202", "module_title": "Distributed System Design & Trade-Off RFCs", "catalog_version": "2026.2", "domain": "Architecture", "skills_covered": "System Design", "estimated_hours": 10.0, "modality": "MENTOR_SESSION", "target_scenarios": "PROMOTION", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-006", "module_id": "MOD-LEAD-203", "module_title": "Engineering Leadership & Cross-Team Mentoring", "catalog_version": "2026.2", "domain": "Leadership", "skills_covered": "Leadership", "estimated_hours": 6.0, "modality": "MENTOR_SESSION", "target_scenarios": "PROMOTION", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-007", "module_id": "MOD-PY-301", "module_title": "Python Fast-Track for .NET Developers", "catalog_version": "2026.2", "domain": "Polyglot Engineering", "skills_covered": "Python", "estimated_hours": 5.0, "modality": "SELF_PACED", "target_scenarios": "POC_SHIFT", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-008", "module_id": "MOD-LANG-302", "module_title": "LangChain RAG Workflows & Prompt Guardrails", "catalog_version": "2026.2", "domain": "GenAI", "skills_covered": "LangChain", "estimated_hours": 6.0, "modality": "SANDBOX_POC", "target_scenarios": "POC_SHIFT", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "CAT-009", "module_id": "MOD-GCP-303", "module_title": "GCP Vertex AI & Cloud Run PoC Deployment", "catalog_version": "2026.2", "domain": "Cloud AI", "skills_covered": "GCP", "estimated_hours": 5.0, "modality": "SANDBOX_POC", "target_scenarios": "POC_SHIFT", "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
        ],
    )

    # DS14: Module prerequisites (JSON, L&D)
    written["DS14"] = _write_json(
        output_dir / "DS14_module_prerequisites.json",
        [
            {"record_id": "PRE-001", "module_id": "MOD-GIT-101", "prerequisites": [], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-002", "module_id": "MOD-DOCKER-102", "prerequisites": ["MOD-GIT-101"], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-003", "module_id": "MOD-ML-103", "prerequisites": ["MOD-DOCKER-102"], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-004", "module_id": "MOD-CLOUD-201", "prerequisites": [], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-005", "module_id": "MOD-SYSDES-202", "prerequisites": ["MOD-CLOUD-201"], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-006", "module_id": "MOD-LEAD-203", "prerequisites": ["MOD-SYSDES-202"], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-007", "module_id": "MOD-PY-301", "prerequisites": [], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-008", "module_id": "MOD-LANG-302", "prerequisites": ["MOD-PY-301"], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
            {"record_id": "PRE-009", "module_id": "MOD-GCP-303", "prerequisites": ["MOD-LANG-302"], "source_version": "2026.2", "event_timestamp": "2026-10-01T00:00:00Z"},
        ],
    )

    # DS15: Evaluation rubric templates (JSON, SME)
    rubrics = [
        ("RUB-GIT-101", "MOD-GIT-101", "Submit PR Passing Branch & Lint Gate", "Create feature branch, rebase cleanly, pass commit-lint checks.", 80.0, "REPORTING_MANAGER"),
        ("RUB-DOCKER-102", "MOD-DOCKER-102", "Containerize ML API in Docker", "Build slim Dockerfile + docker-compose healthcheck.", 80.0, "SME_ASSESSOR"),
        ("RUB-ML-103", "MOD-ML-103", "Train & Validate Baseline Classifier", "Log metrics, confusion matrix, and drift baseline.", 82.0, "SME_ASSESSOR"),
        ("RUB-CLOUD-201", "MOD-CLOUD-201", "Multi-AZ Failover Blueprint", "Design cloud failover and IAM least-privilege policy.", 85.0, "SME_ASSESSOR"),
        ("RUB-SYSDES-202", "MOD-SYSDES-202", "Author Distributed System RFC", "Defend scaling, caching, and SLA trade-offs.", 85.0, "SME_ASSESSOR"),
        ("RUB-LEAD-203", "MOD-LEAD-203", "Lead Cross-Squad Design Review", "Facilitate architecture review and mentoring plan.", 80.0, "REPORTING_MANAGER"),
        ("RUB-PY-301", "MOD-PY-301", "Typed Python Async Service", "Convert .NET service pattern into tested Python API.", 80.0, "POC_LEAD"),
        ("RUB-LANG-302", "MOD-LANG-302", "Build Grounded LangChain RAG Chain", "Implement chunking, retrieval citations, and eval.", 82.0, "POC_LEAD"),
        ("RUB-GCP-303", "MOD-GCP-303", "Deploy GenAI PoC on GCP Cloud Run", "Serve Vertex AI endpoint with latency & safety checks.", 85.0, "SME_ASSESSOR"),
    ]
    written["DS15"] = _write_json(
        output_dir / "DS15_evaluation_rubric_templates.json",
        [
            {
                "record_id": f"REC-{rid}",
                "rubric_id": rid,
                "module_id": mid,
                "rubric_version": "v1.0",
                "practical_task_title": title,
                "practical_task_spec": spec,
                "pass_threshold_score": thresh,
                "designated_reviewer_role": rev,
                "criteria": [
                    {"criterion": "Technical correctness & reproducibility", "weight": 0.6},
                    {"criterion": "Documentation & operational safety", "weight": 0.4},
                ],
                "source_version": "v1.0",
                "event_timestamp": "2026-10-01T00:00:00Z",
            }
            for rid, mid, title, spec, thresh, rev in rubrics
        ],
    )

    # DS16: SME reviewer directory (CSV, L&D)
    written["DS16"] = _write_csv(
        output_dir / "DS16_sme_reviewer_directory.csv",
        [
            {"record_id": "SME-REC-01", "sme_id": "SME-01", "display_name": "Dr. Kavita Rao", "specialty_domain": "ML & Docker", "department": "Applied AI Engineering", "reviewer_role": "SME_ASSESSOR", "source_version": "v1.0", "event_timestamp": "2026-01-01T00:00:00Z"},
            {"record_id": "SME-REC-02", "sme_id": "SME-02", "display_name": "Arjun Mehta", "specialty_domain": "System Design & Cloud", "department": "Core Platform Engineering", "reviewer_role": "SME_ASSESSOR", "source_version": "v1.0", "event_timestamp": "2026-01-01T00:00:00Z"},
            {"record_id": "SME-REC-03", "sme_id": "SME-03", "display_name": "Nisha Kapoor", "specialty_domain": "LangChain & GCP Vertex AI", "department": "Digital Commerce", "reviewer_role": "SME_ASSESSOR", "source_version": "v1.0", "event_timestamp": "2026-01-01T00:00:00Z"},
            {"record_id": "SME-REC-04", "sme_id": "POC-01", "display_name": "HARIPRIYA GALLA", "specialty_domain": "Python Async Services & LangChain RAG", "department": "Applied AI Engineering", "reviewer_role": "POC_LEAD", "source_version": "v1.0", "event_timestamp": "2026-01-01T00:00:00Z"},
        ],
    )

    # DS17: Historical assessment results (CSV, SME/L&D) -> feeds OLAP fairness & point-in-time analytics
    written["DS17"] = _write_csv(
        output_dir / "DS17_historical_assessment_results.csv",
        [
            {"record_id": "HIS-01", "assessment_id": "ASM-201", "employee_id": "EMP201", "module_id": "MOD-DOCKER-102", "pre_score": 56.0, "post_score": 87.0, "passed": 1, "sme_id": "SME-01", "assessed_at": "2025-10-15T16:00:00Z", "source_version": "v1.0", "event_timestamp": "2025-10-15T16:00:00Z"},
            {"record_id": "HIS-02", "assessment_id": "ASM-202", "employee_id": "EMP202", "module_id": "MOD-SYSDES-202", "pre_score": 64.0, "post_score": 91.0, "passed": 1, "sme_id": "SME-02", "assessed_at": "2025-11-20T16:00:00Z", "source_version": "v1.0", "event_timestamp": "2025-11-20T16:00:00Z"},
        ],
    )

    # DS18: HRMS leave records (CSV, HR)
    written["DS18"] = _write_csv(
        output_dir / "DS18_hrms_leave_records.csv",
        [
            {"record_id": "LV-EMP102", "employee_id": "EMP102", "event_type": "APPROVED_LEAVE", "start_date": "2026-12-21", "end_date": "2026-12-25", "weekly_available_hours": 0.0, "load_severity": "CRITICAL", "source_version": "v1.0", "event_timestamp": "2026-12-01T09:00:00Z"},
            {"record_id": "LV-EMP202", "employee_id": "EMP202", "event_type": "APPROVED_LEAVE", "start_date": "2025-10-06", "end_date": "2025-10-17", "weekly_available_hours": 0.0, "load_severity": "CRITICAL", "source_version": "v1.0", "event_timestamp": "2025-10-01T09:00:00Z"},
        ],
    )

    # DS19: Employee shift records (CSV, HR)
    written["DS19"] = _write_csv(
        output_dir / "DS19_employee_shift_records.csv",
        [
            {"record_id": "SHF-EMP201", "employee_id": "EMP201", "event_type": "ROTATIONAL_NIGHT", "start_date": "2025-09-01", "end_date": "2025-09-30", "weekly_available_hours": 3.0, "load_severity": "HIGH", "source_version": "v1.0", "event_timestamp": "2025-08-28T08:00:00Z"},
            {"record_id": "SHF-EMP101", "employee_id": "EMP101", "event_type": "DAY_GENERAL", "start_date": "2026-12-07", "end_date": "2026-12-31", "weekly_available_hours": 6.0, "load_severity": "LOW", "source_version": "v1.0", "event_timestamp": "2026-12-01T08:00:00Z"},
        ],
    )

    # DS20: Calendar availability (JSON, Employee)
    written["DS20"] = _write_json(
        output_dir / "DS20_calendar_availability.json",
        [
            {"record_id": "CAL-EMP101", "employee_id": "EMP101", "event_type": "BASELINE_CAPACITY", "start_date": "2026-12-07", "end_date": "2026-12-13", "weekly_available_hours": 6.0, "load_severity": "LOW", "source_version": "v1.0", "event_timestamp": "2026-12-01T08:00:00Z"},
            {"record_id": "CAL-EMP102", "employee_id": "EMP102", "event_type": "BASELINE_CAPACITY", "start_date": "2026-12-07", "end_date": "2026-12-20", "weekly_available_hours": 8.0, "load_severity": "MODERATE", "source_version": "v1.0", "event_timestamp": "2026-12-01T08:00:00Z"},
            {"record_id": "CAL-EMP103", "employee_id": "EMP103", "event_type": "BASELINE_CAPACITY", "start_date": "2026-12-07", "end_date": "2026-12-20", "weekly_available_hours": 6.0, "load_severity": "MODERATE", "source_version": "v1.0", "event_timestamp": "2026-12-01T08:00:00Z"},
            {"record_id": "CAL-EMP104", "employee_id": "EMP104", "event_type": "BASELINE_CAPACITY", "start_date": "2026-12-07", "end_date": "2026-12-13", "weekly_available_hours": None, "load_severity": "LOW", "source_version": "v1.0", "event_timestamp": "2026-12-01T08:00:00Z"},
        ],
    )

    # DS21: Sprint and release calendars (JSON, Project Manager)
    written["DS21"] = _write_json(
        output_dir / "DS21_sprint_release_calendars.json",
        [
            {"record_id": "SPR-EMP101", "employee_id": "EMP101", "event_type": "RELEASE_CRUNCH", "start_date": "2026-12-14", "end_date": "2026-12-21", "weekly_available_hours": 2.0, "load_severity": "HIGH", "source_version": "v1.0", "event_timestamp": "2026-12-03T10:00:00Z"},
        ],
    )

    # DS22: PoC milestones and deadlines (JSON, PoC Manager)
    written["DS22"] = _write_json(
        output_dir / "DS22_poc_milestones.json",
        [
            {"record_id": "POC-MS-EMP103", "employee_id": "EMP103", "event_type": "POC_DEMO", "start_date": "2026-12-28", "end_date": "2027-01-04", "weekly_available_hours": 1.5, "load_severity": "CRITICAL", "source_version": "v1.0", "event_timestamp": "2026-12-03T12:00:00Z"},
        ],
    )

    # DS23: Work-schedule change events (JSON, HR/Manager)
    written["DS23"] = _write_json(
        output_dir / "DS23_work_schedule_change_events.json",
        [
            {"record_id": "EVT-SCH-EMP101", "employee_id": "EMP101", "event_type": "RELEASE_CRUNCH", "start_date": "2026-12-14", "end_date": "2026-12-27", "weekly_available_hours": 1.5, "load_severity": "HIGH", "source_version": "v1.0", "event_timestamp": "2026-12-04T09:00:00Z"},
        ],
    )

    # DS24: Meeting transcripts (TXT, Project Team)
    written["DS24"] = _write_txt_docs(
        output_dir / "DS24_meeting_transcripts.txt",
        [
            {
                "doc_id": "TRN-EMP101",
                "employee_id": "EMP101",
                "title": "Week-1 Applied AI Squad Onboarding Transcript",
                "formal_ref": "JD-AI-ENG@v2.0",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-28T15:00:00Z",
                "content": "[Tech Lead]: Ananya, make sure your Docker Compose sandbox mounts the DVC cache and run Git commit-lint before Tuesday 4pm PM triage.",
            }
        ],
    )

    # DS25: Knowledge transfer documents (TXT, Technical Team)
    written["DS25"] = _write_txt_docs(
        output_dir / "DS25_kt_documents.txt",
        [
            {
                "doc_id": "KT-EMP103",
                "employee_id": "EMP103",
                "title": "GenAI PoC Architecture & LangChain KT",
                "formal_ref": "POC-GENAI-01",
                "source_version": "v1.0",
                "event_timestamp": "2026-12-02T14:00:00Z",
                "content": "KT handoff for Meera: wrap LangChain retrieval chains in Python FastAPI and deploy containers to GCP Cloud Run calling Vertex AI.",
            }
        ],
    )

    # DS26: Meeting notes (TXT, Project Manager)
    written["DS26"] = _write_txt_docs(
        output_dir / "DS26_meeting_notes.txt",
        [
            {
                "doc_id": "MTG-EMP102",
                "employee_id": "EMP102",
                "title": "Senior Engineer Promotion Readiness Sync Notes",
                "formal_ref": "JD-SR-ENG@v2.0",
                "source_version": "v1.0",
                "event_timestamp": "2026-11-25T16:00:00Z",
                "content": "Action items for Rohan: complete Cloud multi-region lab and present a distributed System Design RFC to demonstrate Leadership.",
            }
        ],
    )

    # DS27: Technical guides and PoC documentation (TXT, SME)
    written["DS27"] = _write_txt_docs(
        output_dir / "DS27_tech_guides_poc_docs.txt",
        [
            {
                "doc_id": "GUIDE-GCP-LANGCHAIN",
                "employee_id": "EMP103",
                "title": "SME Guide: LangChain & GCP Vertex AI PoC Guardrails",
                "formal_ref": "POC-GENAI-01",
                "source_version": "v1.2",
                "event_timestamp": "2026-12-02T16:30:00Z",
                "content": "SME standard: Use Python 3.11, LangChain LCEL retrieval chains, GCP Vertex AI text embeddings, and automated PII redaction before demo sign-off.",
            }
        ],
    )

    # Corrupt sample to verify DLQ & permanent parse error handling
    corrupt_path = output_dir / "corrupt_feed_sample.json"
    corrupt_path.write_text(
        '{"record_id": "CORRUPT-999", "employee_id": "EMP104", "broken_json": [1, 2, ',
        encoding="utf-8",
    )
    written["corrupt_feed_sample"] = corrupt_path

    return written


if __name__ == "__main__":
    base = Path(__file__).resolve().parents[3] / "data" / "raw_sources"
    paths = write_synthetic_dataset(base)
    print(f"Generated {len(paths)} raw source files (DS01..DS27 + corrupt sample) in {base}")
