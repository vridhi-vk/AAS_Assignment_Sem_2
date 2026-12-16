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
| **`EMP104`** | Malformed | Developer | AI Engineer | Incomplete | Missing fields | Missing | Quarantine |

## 3. Provenance, Immutability, Privacy & Temporal Controls
- **Bronze Immutability**: Each ingestion run writes to an immutable run partition (`storage/bronze/dataset_version=<ver>/run_id=<run_id>/source_id=<sid>/`) and refuses to overwrite existing partitions (`FileExistsError`), keeping `bronze_manifest.jsonl` consistent.
- **Privacy-Safe Quarantine**: `QuarantineStore` logs only the Bronze record ID, source reference, validation status, violation codes, and masked-field metadata—never duplicating sensitive `raw_payload` values.
- **Fail-Closed Validation Gate**: `Member2IngestionPipeline.run()` requires an external `validation_gate` from Member 3 (unless `allow_passthrough_demo=True` is explicitly passed for standalone demo runs).
- **Portable Provenance**: `original_source_ref` stores project-relative references (e.g., `data/raw_sources/DS01_employee_master_profile.csv`).
- **Temporal & Fairness Controls in DuckDB OLAP**: `fact_competency_snapshots` includes `as_of_timestamp` for leakage-free point-in-time reads, and `fact_schedule_capacity_weekly` keeps leave/shift capacity separate from competency outcomes (`fact_learning_outcomes`).
