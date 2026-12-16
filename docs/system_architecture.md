# 3. High-Level System Architecture

## 3.1 Architecture Overview

The proposed AI-enabled Learning and Development competency development system adopts a modular, layered and event-driven architecture to support new-hire onboarding, internal promotion readiness and temporary work-stack or project transitions.

The architecture separates data ingestion, quality validation, multi-layer storage, feature engineering, learning plan generation, evaluation, scheduling and presentation into independently testable components.

A central orchestration layer coordinates execution across these components while supporting monitoring, versioning, failure handling and traceability.

## 3.2 Architectural Principles

The system is designed according to the following principles:

- Separation of concerns through modular architecture.
- Medallion-inspired separation of raw and cleansed data.
- Shared feature transformations across employee journeys.
- Consistent offline and online feature retrieval.
- Event-driven schedule recalculation.
- Configuration-driven execution and monitoring.
- Human-supervised AI recommendations.
- Privacy and governance throughout the data lifecycle.
- Reproducibility through versioned inputs, transformations and outputs.
- Independent component testing and incremental integration.

The prototype is implemented as a modular Python application rather than a distributed microservice deployment to minimise infrastructure complexity.

## 3.3 Data Source Layer

The system receives structured, semi-structured and unstructured data across employee and role profiles, learning and rubric catalogues, schedule and workload signals, and ad hoc contextual documents.

Enterprise data sources are represented through realistic synthetic datasets using CSV, JSON and document files.

The complete logical source inventory is maintained in data_source_mapping.md.

## 3.4 Data Ingestion and Storage Layer

The ingestion layer collects heterogeneous source records through batch, on-demand and event-driven mechanisms.

Incoming records are initially stored in the Bronze layer with source identifiers, timestamps, versions and provenance information.

Validated and normalised records are maintained in the Silver layer.

Specialised downstream stores support distinct workloads:

- OLAP storage for historical analytics and reporting.
- Vector and document storage for semantic retrieval of approved contextual information.
- OLTP storage for operational learning plans, evaluation checkpoints, approvals and timeline versions.

## 3.5 Data Quality and Governance Layer

Automated quality gates perform schema validation, mandatory-field checks, version consistency checks, feedback conflict detection and privacy scrubbing.

Invalid records are routed to restricted quarantine storage and prevented from entering downstream feature engineering and learning plan generation.

Sensitive information is protected through role-appropriate access controls and data minimisation.

## 3.6 Feature Engineering and Unified Feature Store

The feature engineering layer converts validated employee information into standardised competency, role-fitment, skill-gap, learning urgency and scheduling-capacity features.

A unified feature registry maintains feature definitions, versions, source references and transformation logic.

The same transformation logic is used across offline and online processing to minimise training-serving skew.

Point-in-time data retrieval prevents the use of future information during historical processing and backtesting.

Competency assessment features remain logically separated from scheduling availability features to prevent unfair penalties associated with approved leave or rotational shifts.

## 3.7 Learning Plan and Evaluation Layer

The learning plan engine consumes validated competency features, learning resources and relevant contextual evidence.

It generates ordered and prerequisite-aware training recommendations for the three employee journeys.

Each recommended learning module includes practical evaluation criteria, measurable deliverables, pass thresholds and designated reviewers.

AI-assisted generation may be used to produce recommendation explanations and draft evaluation rubrics. Deterministic validation and scheduling rules enforce mandatory constraints.

Generated plans remain in draft status until reviewed and approved by authorised stakeholders.

## 3.8 Dynamic Scheduling and Event Processing

Schedule-change events are received through an event listener.

Events are validated before affected learning plans are retrieved from the operational store.

The scheduling engine recalculates learning timelines and evaluation checkpoints while preserving completed activities, module prerequisites and competency requirements.

The revised timeline is stored as a new version with a recorded difference from the previous timeline.

Duplicate event processing must not create duplicate schedule revisions.

Significant schedule changes are subject to the defined human review policy.

## 3.9 Orchestration Layer

A central workflow orchestration layer coordinates the end-to-end sequence:

Ingestion → Quality Gates → Feature Engineering and Store → Plan and Evaluation Generation → Schedule Event Processing.

The orchestration layer supports batch execution, on-demand plan generation and event-driven schedule updates.

Stage-level logging captures execution status, timestamps, run identifiers, errors and applicable version information.

Transient operational failures may trigger controlled retries. Invalid business records are quarantined rather than repeatedly retried.

## 3.10 Versioning and Observability

The architecture maintains version information for:

- Source datasets and job descriptions.
- Feature definitions and transformation configurations.
- Scoring rules, prompts and model configurations.
- Learning plans and evaluation rubrics.
- Learning schedules and timeline revisions.

Monitoring mechanisms capture processing latency, pipeline failures, data quality issues, competency requirement changes and recurring schedule slippage.

Potential drift indicators trigger investigation and controlled review of feature definitions or recommendation logic.

## 3.11 Presentation and Human Interaction

A Streamlit-based prototype interface (planned, Member 1/5) will provide employee scenario selection, quality validation results, competency gap analysis, generated learning plans, evaluation criteria, schedule revisions and relevant execution information.

Managers, L&D partners and SME assessors retain responsibility for reviewing AI-generated recommendations.

The system does not independently make promotion, probation or other consequential employment decisions.

## 3.12 Technology Stack and Design Trade-offs

| Component | Technology | Justification |
|---|---|---|
| Core implementation | Python | Shared implementation language and data ecosystem |
| Data processing | Pandas | Suitable for prototype data transformations |
| Schema validation | Rule-based Python + dataclasses | Explicit, testable rule catalogue (`schema_rules.py`, `gate.py`); Pydantic not needed |
| Bronze storage | CSV, JSON and document files | Portable source representation |
| Silver storage | Parquet | Typed and efficient structured storage |
| OLAP | DuckDB | Embedded analytical processing |
| Vector storage | ChromaDB | Local semantic document retrieval |
| OLTP | SQLite | Lightweight transactional storage |
| Feature store | Custom: DuckDB + Parquet (offline), SQLite (online), metadata registry | Point-in-time snapshots and low-latency serving without extra infrastructure |
| AI-assisted generation | Rule-based logic and optional LLM | Flexible and explainable recommendation generation |
| Orchestration | Stage runner `src/run_pipeline.py` (Prefect wrapper planned for Task 6) | Ordered stages, stage logs, stop-on-failure; Prefect adds scheduling and retries later |
| Configuration | YAML | Version-controlled configuration management |
| Monitoring | Python Logging | Stage-level execution tracking |
| Testing | Pytest | Automated component and integration validation |
| Presentation | Streamlit (planned) | Rapid interactive prototype development |
| Version control | Git and GitHub | Team collaboration and change tracking |

The selected stack prioritises reproducibility, manageable implementation effort and local execution.

Distributed processing, enterprise-grade identity management and large-scale infrastructure deployment are outside the initial prototype scope.

## 3.13 Team Integration Model

The architecture is implemented collaboratively by five team members.

Member 1 owns architecture, orchestration, versioning, monitoring and integration coordination.

Member 2 owns multi-source ingestion and specialised storage.

Member 3 owns data quality, privacy and governance.

Member 4 owns feature engineering and unified feature retrieval.

Member 5 owns personalised learning plan generation, evaluation and dynamic scheduling.

All components follow agreed data contracts and versioning conventions. Each component is independently tested before integration into the shared application.

## 3.14 Architecture Diagram

The high-level architecture diagram is maintained in the diagrams directory as high_level_architecture.mmd (Mermaid source; a PNG export is not included in this submission).

Detailed component interfaces, execution sequences and data contracts are defined in [LLD.md](LLD.md); the implemented flow is described in [project_layout.md](project_layout.md).