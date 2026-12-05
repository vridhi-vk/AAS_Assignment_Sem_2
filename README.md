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

![High-Level Architecture](diagrams/high_level_architecture.png)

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

- [Problem Formulation](docs/problem_formulation.md)
- [CONOPS](docs/conops.md)
- [Data Source Mapping](docs/data_source_mapping.md)
- [Success Metrics](docs/success_metrics.md)
- [System Architecture](docs/system_architecture.md)
- [Member 2: Data Ingestion & Storage Guide](docs/member2_README.md)
- [Member 2: Storage Architecture](docs/storage_architecture.md)
- [Member 2: Team Handoff Guide](docs/handoff_guide.md)

## Development Environment

Recommended Python version: 3.12

Create a local virtual environment and install the shared project dependencies using requirements.txt.

## Governance

The project uses synthetic employee data.

AI-generated recommendations are subject to human review. The system must not autonomously approve promotions, fail probation or make other consequential employment decisions.

## Project Status

- Problem formulation: Drafted.
- CONOPS: Drafted.
- Data source mapping: Drafted.
- Success metrics: Drafted.
- High-level architecture: Drafted.
- Detailed design: Pending.
- Prototype implementation: Pending integration.

This repository is maintained as a collaborative academic prototype.