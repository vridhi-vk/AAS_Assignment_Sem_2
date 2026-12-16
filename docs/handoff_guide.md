# Team Integration Guide (DS01–DS27 | EMP101–EMP104)

All team members share the exact field names, keys, and identifiers defined in `schemas/common_schema_dictionary.json` and `schemas/source_contracts.json`.

---

## Member 3: Quality Gate & Privacy Scrubbing
- **Raw Sources**: `data/raw_sources/` (`DS01`–`DS27` in CSV/JSON/TXT + `corrupt_feed_sample.json`).
- **Bronze Records**: `BronzeStore(Path("storage/bronze")).read_records("v2.0.0")`.
- **Expected Scenario Decisions**: `EMP101`, `EMP102`, `EMP103` → `PASS`; `EMP104` → `QUARANTINE`.
- Implement `ValidationGate` from `src/storage/validation_contract.py` and pass it to `Member2IngestionPipeline.run(dataset_version="v2.0.0", validation_gate=...)`.

## Member 4: Feature Engineering & Unified Feature Store
- **Silver Parquet Tables**: `storage/silver/parquet/*.parquet` (`employees`, `job_descriptions`, `competency_matrix`, `feedback_records`, `appraisals`, `project_delivery_history`, `tech_stack_assignments`, `learning_modules`, `schedule_signals`, `unsaid_and_poc_reconciliations`, `record_lineage`, etc.).
- **DuckDB OLAP Warehouse**: `storage/olap/olap_warehouse.duckdb` (`OLAPWarehouse.get_point_in_time_snapshots(...)`, `OLAPWarehouse.get_fairness_parity_by_shift()`).

## Member 5: Learning Plan, Evaluation & Dynamic Schedule Engine
- **ChromaDB Vector Store**: `storage/vector_store/chroma_db/` (`VectorDocumentStore.search(query, top_k=5, source_id=..., employee_id=...)`).
- **SQLite OLTP Operational Store**: `storage/oltp/oltp_operational.db` (`OLTPOperationalStore.save_plan(...)`, `update_plan_approval(...)`, `save_schedule_event(...)`, `save_recalculated_timeline(...)`, `get_plan_details(...)`).
