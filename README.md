# AI-Enabled L&D Competency Development System

Architecting AI Systems – Assignment I

## Project Overview

This project demonstrates an end-to-end data and feature pipeline for personalised employee competency development, onboarding, internal career progression and technology-stack transitions.

The system integrates employee information, job descriptions, competency requirements, learning resources and schedule signals to generate customised learning plans, evaluation criteria and adaptive schedules.

## Supported Scenarios

1. New-Hire Onboarding.
2. Internal Promotion and Role Growth.
3. Work-Stack, Assignment and PoC Shifts.
4. Malformed-record validation and quarantine (EMP104: an onboarding profile with a missing JD version and capacity, exposed PII and contradictory feedback).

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

## Technology Stack

In use: Python 3.14.1 (reference runtime), Pandas, Parquet (PyArrow), DuckDB, SQLite, ChromaDB (with a local hashed embedding, no model
download), PyYAML, Pytest and Git. Validation is rule-based Python with dataclasses (no Pydantic). The end-to-end flow
is a small stage runner (`src/run_pipeline.py`).

Orchestration is the in-repo stage runner with JSONL stage logs, failure skipping and bounded retries; a Prefect wrapper and a Streamlit review UI
are not implemented. Versioning uses run manifests (dataset / feature / rule / config hash / git commit / plan versions) plus M2 plan history and `restore_plan_version` for rollback.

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
- [Member 4: Feature Engineering & Feature Store Guide](docs/member4_README.md)
- [Member 4: Feature Metadata Registry](docs/member4_feature_metadata.md)
- [Member 5: Plans, Evaluation & Schedule Engine integration](docs/member5_integration.md)
- [Task 6: Versioning, Observability & Orchestration](docs/task6_observability.md)
- [Project Layout & End-to-End Flow](docs/project_layout.md)
- [Code Review Fixes (what changed and why)](docs/REVIEW_FIXES.md)

## Development Environment

Reference runtime: Python 3.14.1 (the project `.venv`; full test suite 473 passed). From the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
python -m src.run_pipeline                             # the whole project as one flow: ingestion -> governance -> features -> plans -> event listener -> manifest/drift
python -m src.run_pipeline --demo-failures             # same, plus a simulated feed outage (retried) and a corrupt feed (DLQ)
python -m scripts.demo_task5_integrated                # Member 5 on the real flow, with human approvals; writes data/outputs/task5_integrated
python -m src.plan_engine.demo_task5                   # Member 5 engine on mock fixtures (standalone, different modules); writes data/outputs/task5
python -m src.data_ingestion.demo_member2             # Member 2 ingestion/storage demo, all reads via SecureDataAccessService
python -m src.data_governance.demo_member3             # real Member 3 gate over the full pipeline
python -m src.data_governance.demo_member3_governance  # ten governance scenarios in a scratch workspace
```

`python -m src.run_pipeline` runs every stage in order, prints one result table, writes `logs/pipeline_flow_report.json` and exits 1 at the first failed stage (details, stage list and how to add a stage: [docs/project_layout.md](docs/project_layout.md)). The per-member demos remain available for working on one section in isolation.

### Testing in VS Code

Open the `ld_platform` folder itself (the one containing `src/` and `tests/`), not its parent. With the Python
extension installed, select the `.venv` interpreter; the Testing panel then discovers the tests (`pytest.ini` puts the
project root on the import path), and the Run and Debug panel lists ready-made configurations from
`.vscode/launch.json`: the full flow, the flow with the failure demo, every member demo, the Member 4 self-test and all
tests. `.vscode/` is git-ignored, so these settings stay local.

Do not reuse a `.venv` copied from another machine; recreate it. The demos write generated output to `logs/` and `storage/` (git-ignored); this is runtime data, not part of the deliverable.

## Governance

The project uses synthetic employee data.

AI-generated recommendations are subject to human review. The system must not autonomously approve promotions, fail probation or make other consequential employment decisions.

Member 3 implements the quality gate, privacy scrubbing, source-completeness checks, version validation, RBAC and a read boundary over Silver/OLAP/vector/OLTP, quarantine recovery, retention/erasure and audit logging (see [docs/member3_README.md](docs/member3_README.md)). The demos assemble the system through `src/data_governance/composition.py`, which refuses to run with an unsealed boundary. These are DPDP-aligned prototype controls, not a legal compliance claim: identity/authentication is a prototype seam, the boundary is in-process only (it does not stop direct file/database access), PII detection is pattern-based, and retention/erasure are an admin-invoked prototype.

Member 4's feature store is inside the same governance perimeter: consumers read features through
`GovernedFeatureAccess` (RBAC + withholding of values derived from interview/appraisal data), and Member 3's erasure and
retention cover the feature store.

Test status: see `evidence/pipeline/pytest_results.txt` for the last recorded `python -m pytest -q` run
(`evidence/member3/` holds Member 3's earlier evidence pack).

## Project Status

- CONOPS, data source mapping, success metrics, high-level architecture and LLD: Drafted (docs/ and diagrams/).
- Member 2 ingestion and storage (DS01–DS27; Bronze/Silver/OLAP/OLTP/vector): Implemented and tested.
- Member 3 quality gate, privacy and governance: Implemented and tested.
- Member 4 feature engineering and unified feature store (offline DuckDB/Parquet + online SQLite, skew/leakage/fairness audits): Implemented and tested.
- End-to-end flow runner (`python -m src.run_pipeline`): preflight -> ingestion + quality gate -> governance checkpoint -> feature store -> DS23 schedule-event refresh -> plan generation -> schedule-event listener -> observability (manifest + drift).
- Member 5 learning plans, evaluation rubrics and event-driven schedule recalculation (`src/plan_engine`): Implemented and tested; reads M4 features through `GovernedFeatureAccess`, writes versioned plans to M2, humans approve plans and revisions.
- Task 6 versioning / drift monitoring (`src/observability`): Implemented and tested (see [docs/task6_observability.md](docs/task6_observability.md)). Not produced: Prefect wrapper, Streamlit UI. The PDF report is produced at `docs/Architecture_Pipeline_Report.pdf`. The demo video is deferred and not included in this submission.

This repository is maintained as a collaborative academic prototype.
