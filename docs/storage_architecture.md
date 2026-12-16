# Member 2: Data Ingestion & Multi-Layer Storage Architecture (DS01–DS27)

## 1. End-to-End Ingestion & Storage Diagram

```mermaid
flowchart LR
    subgraph Sources["27 Enterprise Sources (DS01..DS27 in CSV, JSON, TXT)"]
        S1["Batch Sources<br/>(DS01, DS03, DS04, DS07-09, DS13-17, DS19)"]
        S2["On-Demand Sources<br/>(DS02, DS05, DS06, DS10-12, DS20, DS24-27)"]
        S3["Event-Driven Sources<br/>(DS18, DS21, DS22, DS23)"]
    end

    subgraph Ingestion["Ingestion & Resilience Layer (Member 2)"]
        RET["Exponential Backoff Retry<br/>(Transient Error Recovery)"]
        DLQ["Dead-Letter Queue<br/>(storage/dlq/dlq_events.jsonl)"]
        AUD["Structured Audit Logger<br/>(logs/ingestion_audit.jsonl)"]
    end

    subgraph Bronze["Bronze Layer (JSON + CSV)"]
        BRZ["Immutable Run-Partitioned JSONL + CSV<br/>(storage/bronze/dataset_version/run_id/source_id)"]
    end

    subgraph M3Gate["Member 3 Quality & Privacy Gate (Required External Hook)"]
        VAL{"ValidationGate Protocol<br/>(Supplied by Member 3)"}
        QUAR["Privacy-Safe Quarantine Metadata<br/>(storage/quarantine/)"]
    end

    subgraph Silver["Silver Layer (Pandas + Parquet)"]
        SLV["16 Canonical Parquet Tables<br/>(storage/silver/parquet/*.parquet)"]
        REC["Unstructured Reconciler<br/>(DS06, DS10-12, DS24-27 vs DS03 JD)"]
    end

    subgraph Serving["Analytical, Operational & Retrieval Layers"]
        OLAP["OLAP Star Warehouse (DuckDB)<br/>(storage/olap/olap_warehouse.duckdb)"]
        OLTP["OLTP Operational Store (SQLite WAL)<br/>(storage/oltp/oltp_operational.db)"]
        VEC["Vector Database (ChromaDB)<br/>(storage/vector_store/chroma_db/)"]
    end

    S1 & S2 & S3 --> RET
    RET -->|"Permanent Parse/I/O Error"| DLQ
    RET -->|"Success (with Provenance)"| BRZ
    RET -.-> AUD
    BRZ --> VAL
    VAL -->|"QUARANTINE"| QUAR
    VAL -->|"PASS / WARN"| SLV
    SLV <--> REC
    SLV --> OLAP
    SLV --> VEC
    OLTP
```

## 2. Canonical Common Schema & Shared Identifiers

To prevent schema drift across team members, [Common Schema Dictionary](../schemas/common_schema_dictionary.json) defines field names, data types, mandatory fields, primary/foreign keys, timestamps, and version identifiers across all entities, aligned with [silver_schema.sql](../schemas/silver_schema.sql), [olap_schema.sql](../schemas/olap_schema.sql), and [oltp_schema.sql](../schemas/oltp_schema.sql).

### Mandatory Employee Scenarios (`DS01`–`DS27`)
| Employee ID | Scenario | Current Role | Target Role / Assignment | Existing Skills | Required Skills | Weekly Hrs | Expected Validation |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **`EMP101`** | Onboarding | New hire | AI Engineer | Python, SQL | ML, Git, Docker | 6 | Pass |
| **`EMP102`** | Promotion | Software Engineer | Senior Engineer | Python, SQL, REST APIs | System Design, Leadership, Cloud | 8 | Pass |
| **`EMP103`** | PoC shift | .NET Developer | GenAI PoC | C#, .NET, SQL | Python, LangChain, GCP | 6 | Pass |
| **`EMP104`** | Onboarding (malformed test record) | Developer | AI Engineer | Incomplete | Missing fields, no JD version | Missing | Quarantine |

## 3. Provenance, Immutability, Privacy & Temporal Controls
- **Bronze Immutability**: Each ingestion run writes to an immutable run partition (`storage/bronze/dataset_version=<ver>/run_id=<run_id>/source_id=<sid>/`) and refuses to overwrite existing partitions (`FileExistsError`), keeping `bronze_manifest.jsonl` consistent.
- **Privacy-Safe Quarantine**: `QuarantineStore` logs only the Bronze record ID, source reference, validation status, violation codes, and masked-field metadata—never duplicating sensitive `raw_payload` values.
- **Fail-Closed Validation Gate**: `Member2IngestionPipeline.run()` requires an external `validation_gate` from Member 3 (unless `allow_passthrough_demo=True` is explicitly passed for standalone demo runs).
- **Portable Provenance**: `original_source_ref` stores project-relative references (e.g., `data/raw_sources/DS01_employee_master_profile.csv`).
- **Temporal & Fairness Controls in DuckDB OLAP**: `fact_competency_snapshots` is stamped with the run's `as_of` and computed only from records whose event time is <= as_of (one snapshot per dataset version, employee and as-of), so `get_point_in_time_snapshots(as_of)` returns what was knowable then; `fact_schedule_capacity_weekly` keeps leave/shift capacity separate from competency outcomes (`fact_learning_outcomes`).
- **Silver is the current snapshot**: each run replaces the Silver tables (quarantine recovery relies on `dataset_versions` naming the producing run). History lives in the immutable Bronze run partitions (replayable), the OLAP point-in-time snapshots and Member 4's offline feature snapshots. `record_lineage` maps every Bronze record to its Silver table and row key (e.g. `feedback_records` / `FB-INT-EMP101`).
- **Effective times reach Silver**: DS09 deliveries and DS12 assignments keep `event_timestamp`, and every reconciliation row carries `source_event_timestamp` (the source document's / assignment's time; `reconciled_at` is only the pipeline clock), so downstream point-in-time filters can work.
- **OLTP versioning (for Member 5)**: every plan version is stored whole in `plan_version_snapshots`; `save_plan` never overwrites a version (a revision must raise `plan_version`), schedule events are idempotent per `event_id` (re-delivery returns `DUPLICATE`, a changed payload is refused), `save_recalculated_timeline` applies an event once and only on top of the current version, and `restore_plan_version` rolls back by saving an earlier version as a new, re-approvable version. Plans carry `feature_id`, `feature_version`, `rule_version` and `lineage_id` (NFR07).
