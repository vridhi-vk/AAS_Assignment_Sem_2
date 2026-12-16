# Project layout (integrated)

| Folder | Owner | Contents |
|---|---|---|
| `src/data_ingestion/` | Member 2 | `ingestion/` (pipeline, reconciler, synthetic data), `storage/` (bronze, silver, OLAP, vector, OLTP), `utils/` (audit logger, retries), `demo_member2.py` |
| `src/data_governance/` | Member 3 | quality gate, privacy/PII, RBAC (`access_control.py`, `secure_access.py`), read boundary, readiness, lifecycle, recovery, retention, `composition.py` (`build_secured_application`), `checkpoint.py` (governance stage of the flow), demos |
| `src/feature_engineering/` | Member 4 | shared transform, leakage guard, registry, offline/online feature store, governed reader, safeguard audits, `stage.py` (feature stages of the flow), LLD facade |
| `src/plan_engine/` | Member 5 | `learning_plan/` (plans, rubrics), `scheduling/` (scheduler, event processor, ledger), `integration/` (adapter over M3 + M4 reads, M2 sink, service), `stage.py` (plan stages of the flow), standalone demo |
| `src/observability/` | Member 1 | Task 6: run manifests (versions, reproducibility hash, rollback candidates) and drift triggers |
| `scripts/` | shared | `demo_task5_integrated.py` (real flow + human approvals; scripts may drive the runner) |
| `src/run_pipeline.py` | shared | the end-to-end flow runner (sequencer only, no business logic) |
| `src/check_config.py`, `config/`, `docs/LLD.md` | Member 1 | metrics config and design contracts |

Import roots: `src.data_ingestion.*`, `src.data_governance.*`, `src.feature_engineering`, `src.plan_engine.*`, `src.observability`.

## Running the whole project as one flow

```powershell
python -m src.run_pipeline                    # ingestion -> governance -> features, one report, exit code 0/1
python -m src.run_pipeline --save-evidence    # also writes evidence/pipeline/flow_report.json + feature_report.json
python -m src.run_pipeline --as-of 2026-12-08T09:00:00Z --dataset-version v2.0.0
python -m src.run_pipeline --generate-data    # only into an EMPTY data/raw_sources (never overwrites files)
python -m src.run_pipeline --debug            # print the traceback of a failed stage
python -m src.run_pipeline --demo-failures    # also inject a simulated DS20 outage (retried) + a corrupt feed (DLQ)
```

| # | Stage | Owner | What it does | Blocks the next stage when |
|---|---|---|---|---|
| 1 | `preflight` | Member 1 | `metrics_config.yaml` sections, schema files, DS01-DS27 present | anything is missing |
| 2 | `ingestion_quality_gate` | Member 2 + 3 | ingest 27 sources, quality gate (PASS / WARN / QUARANTINE), PII masking, Bronze / Silver / OLAP / Vector / OLTP, read boundary sealed | the pipeline raises |
| 3 | `governance_checkpoint` | Member 3 | stores sealed, RBAC probes refused (incl. promotion notes / resumes withheld from document search), source completeness `downstream_ready`, shared catalogues (DS03/04/13/14/15) complete, per-employee readiness | a store is unsealed, a probe is allowed, a mandatory source is not ready, or any catalogue record was quarantined |
| 4 | `feature_store` | Member 4 | governed reads -> shared transformer -> offline + online store; skew / leakage / fairness audits | an audit fails, a quarantined employee reaches the store, or the features are not exactly the governance-cleared employees (an employee whose data did not exist yet at `--as-of` is reported as `POINT_IN_TIME_UNAVAILABLE`, never computed from later data) |
| 5 | `schedule_event_refresh` | Member 4 | every DS23 schedule-change event still relevant at the as-of is read from the data and evaluated on the day it takes effect, with vs without the event (EMP101: 2.0 -> 1.5 h/wk on 2026-12-14; 6.0 h/wk in the baseline plan) | competency features change |
| 6 | `plan_generation` | Member 5 | governed M4 features + catalogue / rubrics / reviewers / availability -> draft plan, evaluation criteria, dated schedule, written to M2 (EMP101-103; EMP104 gets `NO_VALIDATED_PROFILE`) | a cleared employee has no plan, a quarantined one has a plan, or a plan took over 30 s |
| 7 | `schedule_event_listener` | Member 5 | DS23 events -> recalculated timeline held as a revision for human approval (5 s target); events for a plan nobody approved yet are held as `awaiting_plan_approval` | an event is rejected / failed / conflicting or exceeds 5 s |
| 8 | `observability` | Member 1 | version manifest appended to `storage/observability/run_manifests.jsonl`, comparison with the previous run, drift triggers | never blocks; triggers are reported for human review |

Each stage writes a `STAGE_STARTED` + `STAGE_COMPLETED` / `STAGE_FAILED` event to `logs/pipeline_flow.jsonl`. After a
failure every later stage is recorded as `SKIPPED` (and never starts), and the exit code is 1. The full report is
`logs/pipeline_flow_report.json`. The log and report carry ids, counts and codes only, never record payloads.

**Adding a stage (e.g. Member 5):** write `def my_stage(ctx: FlowContext) -> dict` in your own package, read what you need
from `ctx.state` (the live `app`, `ingestion_summary`, `feature_service`, ...), raise `StageFailed` to block later stages,
and add one `StageSpec(name, owner, description, my_stage)` to `DEFAULT_STAGES` in `src/run_pipeline.py`. Do not import
`src.run_pipeline` from your package (guarded by `tests/test_architecture_segregation.py`).

## Dependency rules (enforced by `tests/test_architecture_segregation.py`)

```
run_pipeline.py  ->  all packages                                                (nothing imports run_pipeline)
plan_engine  ->  data_governance (composition, secure_access), feature_engineering (GovernedFeatureAccess),
                 data_ingestion.storage.oltp_store (ScheduleEventConflict only)
observability  ->  nothing (pure functions over dicts)
feature_engineering  ->  data_governance (checkpoint, composition, readiness, secure_access)
                         consumers outside Member 4 read features only via feature_engineering.GovernedFeatureAccess
                         (guarded by tests/test_member4_governed_reads.py)
                     ->  data_ingestion (storage.vector_store embedding helper, utils.audit_logger only)
data_ingestion  <->  data_governance      pre-existing coupling: pipeline.py and demo_member2.py call Member 3's
                                          audit / context / versioning / composition helpers. Pinned, not widened.
data_ingestion, data_governance  -/->  feature_engineering                (Member 4 is strictly downstream)
```

## Other commands

```powershell
python -m pytest tests -q
python -m src.data_ingestion.demo_member2
python -m src.data_governance.demo_member3
python -m src.data_governance.demo_member3_governance
python -m src.feature_engineering --export-artifacts
python -m src.feature_engineering --demo
python -m src.feature_engineering --self-test
```

