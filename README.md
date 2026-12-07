# AI-Enabled L&D Competency Development System

Architecting AI Systems – Assignment I

## Project Overview

This project demonstrates an end-to-end data and feature pipeline for personalised employee competency development, onboarding, internal career progression and technology-stack transitions.

The system integrates employee information, job descriptions, competency requirements, learning resources and schedule signals to generate customised learning plans, evaluation criteria and adaptive schedules.

## Supported Scenarios

1. New-Hire Onboarding.
2. Internal Promotion and Role Growth.
3. Work-Stack, Assignment and PoC Shifts.
4. Malformed Record Validation and Quarantine.

## Architecture

The system follows a modular, layered and event-driven architecture with:

- Multi-source data ingestion.
- Bronze and Silver storage.
- Automated quality and privacy gates.
- OLAP, OLTP and vector storage.
- Feature engineering and unified feature retrieval.
- Learning plan and evaluation generation.
- Dynamic schedule recalculation.
- Workflow orchestration, monitoring and versioning.
- Human review and approval.

Architecture diagram (Mermaid source, renders on GitHub/VS Code): [diagrams/high_level_architecture.mmd](diagrams/high_level_architecture.mmd). Further diagrams: [CONOPS](diagrams/conops.mmd), [data ingestion flow](diagrams/data_ingestion_flow.mmd), [human–AI interaction](diagrams/human_ai_interaction.mmd).

## Proposed Technology Stack

Python, Pandas, Pydantic, Parquet, DuckDB, SQLite, ChromaDB, Prefect, PyYAML, Pytest, Streamlit and Git.

## Team Responsibilities

| Member | Responsibility |
|---|---|
| Member 1 | Architecture, CONOPS, orchestration, versioning and observability |
| Member 2 | Data ingestion and multi-layer storage |
| Member 3 | Data quality, privacy and governance |
| Member 4 | Feature engineering and unified feature store |
| Member 5 | Learning plan, evaluation and dynamic scheduling |

## Project Documentation

- [CONOPS](docs/conops.md)
- [Data Source Mapping](docs/data_source_mapping.md)
- [Success Metrics](docs/success_metrics.md)
- [System Architecture](docs/system_architecture.md)
- [Low-Level Design](docs/LLD.md)
- [Member 2: Data Ingestion & Storage Guide](docs/member2_README.md)
- [Member 2: Storage Architecture](docs/storage_architecture.md)
- [Member 2: Team Handoff Guide](docs/handoff_guide.md)
- [Member 3: Data Quality, Privacy & Governance Guide](docs/member3_README.md)

## Development Environment

Tested with Python 3.14.7 (3.12+ recommended). From the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
python -m src.demo_member2             # Member 2 ingestion/storage demo, all reads via SecureDataAccessService
python -m src.demo_member3             # real Member 3 gate over the full pipeline
python -m src.demo_member3_governance  # ten governance scenarios in a scratch workspace
```

Do not reuse a `.venv` copied from another machine; recreate it. The demos write generated output to `logs/` and `storage/` (git-ignored); this is runtime data, not part of the deliverable.

## Governance

The project uses synthetic employee data.

AI-generated recommendations are subject to human review. The system must not autonomously approve promotions, fail probation or make other consequential employment decisions.

Member 3 implements the quality gate, privacy scrubbing, source-completeness checks, version validation, RBAC and a read boundary over Silver/OLAP/vector/OLTP, quarantine recovery, retention/erasure and audit logging (see [docs/member3_README.md](docs/member3_README.md)). The demos assemble the system through `src/composition.py`, which refuses to run with an unsealed boundary. These are DPDP-aligned prototype controls, not a legal compliance claim: identity/authentication is a prototype seam, the boundary is in-process only (it does not stop direct file/database access), PII detection is pattern-based, and retention/erasure are an admin-invoked prototype.

Test status: see `evidence/member3/pytest_results.txt` for the last recorded `python -m pytest -q` run.

## Project Status

- CONOPS, data source mapping, success metrics, high-level architecture and LLD: Drafted (docs/ and diagrams/).
- Member 2 ingestion and storage (DS01–DS27; Bronze/Silver/OLAP/OLTP/vector): Implemented and tested.
- Member 3 quality gate, privacy and governance: Implemented and tested.
- Member 1 orchestration/Streamlit, Member 4 (feature engineering/store) and Member 5 (learning plans, rubrics, scheduling): specified in the LLD and diagrams; **their code is not part of this repository snapshot**. Member 3 exposes the contracts they must call (`readiness.py`, `SecureDataAccessService`).

This repository is maintained as a collaborative academic prototype.