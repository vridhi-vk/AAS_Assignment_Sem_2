# Team Integration Guide (DS01–DS27 | EMP101–EMP104)

All team members share the exact field names, keys, and identifiers defined in `schemas/common_schema_dictionary.json` and `schemas/source_contracts.json`.

---

## Member 3: Quality Gate & Privacy Scrubbing
- **Raw Sources**: `data/raw_sources/` (`DS01`–`DS27` in CSV/JSON/TXT + `corrupt_feed_sample.json`).
- **Bronze Records**: `BronzeStore(Path("storage/bronze")).read_records("v2.0.0")`.
- **Expected Scenario Decisions**: `EMP101`, `EMP102`, `EMP103` → `PASS`; `EMP104` → `QUARANTINE`.
- Implement `ValidationGate` from `src/data_ingestion/storage/validation_contract.py` and pass it to `Member2IngestionPipeline.run(dataset_version="v2.0.0", validation_gate=...)`.

## Member 4: Feature Engineering & Unified Feature Store
- **Silver Parquet Tables**: `storage/silver/parquet/*.parquet` (`employees`, `job_descriptions`, `competency_matrix`, `feedback_records`, `appraisals`, `project_delivery_history`, `tech_stack_assignments`, `learning_modules`, `schedule_signals`, `unsaid_and_poc_reconciliations`, `record_lineage`, etc.).
- **DuckDB OLAP Warehouse**: `storage/olap/olap_warehouse.duckdb` (`OLAPWarehouse.get_point_in_time_snapshots(...)`, `OLAPWarehouse.get_fairness_parity_by_shift()`), read through `SecureDataAccessService`. Snapshots are stamped with the run's as-of.
- **Effective times**: use `event_timestamp` (DS09, DS12, all feeds) and `source_event_timestamp` (reconciliations) as point-in-time keys, never `ingestion_timestamp` / `reconciled_at`.

## Member 5: Learning Plan, Evaluation & Dynamic Schedule Engine
- **ChromaDB Vector Store**: `storage/vector_store/chroma_db/` (`VectorDocumentStore.search(query, top_k=5, source_id=..., employee_id=...)`).
- **SQLite OLTP Operational Store**: `storage/oltp/oltp_operational.db` (`OLTPOperationalStore.save_plan(...)` -> saved version, `update_plan_approval(...)`, `save_schedule_event(...)` -> `"NEW"`/`"DUPLICATE"`, `save_recalculated_timeline(plan_id, event_id, from_version, to_version, ...)`, `get_plan_details(...)`, `get_plan_history(...)`, `restore_plan_version(...)`). A revision must raise `plan_version`; an event is applied once; conflicts raise `PlanVersionConflict` / `ScheduleEventConflict`. Fill `feature_id`, `feature_version`, `rule_version` and `lineage_id` on every plan.
- **Features**: read them with `GovernedFeatureAccess.for_project(app.access, root)` and its `get_features(identity, employee_id)` / `get_features_as_of(identity, employee_id, as_of)` (RBAC + withholding of values derived from interview/appraisal data), never from the feature store files. Respect `uncovered_gap_skills` (no catalogue module: needs a human-chosen resource) and `cross_track_module_ids` (module borrowed from another track: reviewer confirms).
