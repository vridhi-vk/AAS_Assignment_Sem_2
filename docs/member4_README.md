# Member 4 - Feature Engineering & Unified Feature Store (Assignment Section 4)

## Run it (from the repository root)

```powershell
python -m src.feature_engineering --export-artifacts   # schemas/feature_registry.json, schemas/feature_store_schema.sql, docs/member4_feature_metadata.md
python -m src.feature_engineering --demo               # M2 -> M3 -> M4 on EMP101-EMP104, writes evidence/member4/
python -m src.feature_engineering --self-test          # built-in assertions, no pytest
python -m pytest tests -q                              # whole team suite (Member 4 tests: tests/test_member4_*.py)
```

## Where it sits

| Upstream | What Member 4 uses |
|---|---|
| Member 1 (`docs/LLD.md`, `config/metrics_config.yaml`) | `FeatureRecord` contract (Section 08), `generate_features / save_features / get_features` (Section 11), fairness thresholds read from `fairness:` in the metrics config |
| Member 2 (`src/data_ingestion/storage/*`, DS01-DS27) | Silver entities; the hash embedding in `vector_store._deterministic_hash_embed` (imported, not copied) |
| Member 3 (`src/data_governance/*`) | `SecureDataAccessService` for **every** read, `evaluate_employee_readiness` before any feature maths, the `FEATURE_PIPELINE` machine role |

## Package layout (`src/feature_engineering/`, dependencies point downward)

| Module | Responsibility |
|---|---|
| `common.py` | constants, exceptions, deterministic parsing / skill normalisation / similarity |
| `models.py` | `PipelineRequest`, `FeatureRecord` |
| `leakage_guard.py` | point-in-time filter, post-outcome field stripping, `verify_clean` |
| `transformer.py` | the ONE transform used offline, online and on schedule events |
| `registry.py` | feature metadata (name, sources, formula, null handling, skew/leakage/fairness safeguards) |
| `store.py` | offline DuckDB + Parquet, online SQLite (WAL) |
| `reader.py` | governed reads only - no store handle, no `trusted_access` |
| `access.py` | `GovernedFeatureAccess`: how Member 5 / a UI reads features (RBAC + withholding of derived restricted values) |
| `service.py` | batch / online / event refresh and the three safeguard audits |
| `api.py`, `artifacts.py`, `demo.py` | LLD facade, schema export, CLI |

## How the three required safeguards work

**Training-serving skew.** Offline batch, online serving and event refresh all call the same
`UnifiedFeatureTransformer.transform`. Every record carries a `transformation_hash` covering the transform
methods, the helper functions, the leakage guard and the alias/constant tables, so any change in what produces a
value changes the hash. `feature_id` is content-addressed, so equal ids imply equal values. The parity audit
recomputes with a freshly constructed transformer and compares what the offline (DuckDB) and online (SQLite)
stores return after a round trip.

**Leakage.** Every temporal feed passes `PointInTimeLeakageGuard` (effective time and `available_at` <= cutoff;
`post_score`, `passed`, `promotion_nominated`, ... stripped), then `verify_clean` independently re-checks the output
and the result is stored in `leakage_guard_verified`. The guard **fails closed**: a temporal row with no effective time
is dropped (strict mode rejects it). The target JD is used only once published and in force (`effective_from` <= as_of).
Silver keeps only the latest employee profile, so a profile recorded **after** the cut-off is refused
(`PointInTimeUnavailableError`; the batch reports the employee as `POINT_IN_TIME_UNAVAILABLE`) instead of leaking later
skills into a backtest. Reconciliation rows are dated by `source_event_timestamp` (the source document's or assignment's
time), never by `reconciled_at` (pipeline wall clock). The leakage audit proves it by perturbation: flipping promotion
outcomes, inflating post scores, adding a future-dated appraisal, a future-dated DS12 assignment, a JD version not yet in
force and an undated delivery row changes no feature, and a future profile is refused.

**Fairness.** Competency/fitment features are computed from a view that structurally excludes shift, leave and
capacity fields; capacity is a separate calculator. The counterfactual audit re-runs each employee with a rotational
night shift and with approved leave, and requires identical competency features, score differences within the
`fairness:` thresholds of `config/metrics_config.yaml` (0 pp), and zero training hours during leave.

## Store semantics

* Offline snapshots are immutable: re-saving identical values is a no-op, re-saving different values under the same
  id raises `FeatureEngineeringError`, and changed values always get a new id. One Parquet file per snapshot, never rewritten.
* A snapshot id is a hash of the feature **values** only. `computed_at`, `execution_mode` and `source_record_ids` (lineage:
  bronze ids embed the ingestion run id) are excluded, so re-running the platform on unchanged data reuses the existing
  snapshot instead of appending a duplicate training row. The first writer's lineage is the one kept; each run's
  lineage remains in the ingestion audit log and `logs/member4_feature_pipeline.jsonl`.
* Point-in-time reads return the **current** snapshot (table `offline_snapshot_pointer`) with the latest
  `as_of_timestamp <= requested`, optionally for one `dataset_version`. Every save moves the pointer, including a save whose
  values already exist, so correcting data and rolling the correction back returns the original snapshot again
  (previously the first-computed snapshot won and the parity audit failed until storage was deleted). Superseded
  snapshots stay in the table; the training frame returns current snapshots only.
* The online store keeps the latest vector per `(employee_id, feature_version)`.
* Two ingestion runs over the same data give identical feature **values**; ids differ because `source_record_ids`
  carry the run's lineage.

## Definitions worth knowing

* `week1_unsaid_responsibility_delta_count` = **distinct** day-1 responsibilities (from DS06/DS24/...) that the formal
  JD does not list. EMP101 = 5. Those five are unverified, so they are also listed in `unknown_skill_ids` and, having no
  catalogue module, in `uncovered_gap_skills`.
* `workstack_poc_delta_count` for EMP103 = 4: the 3 formal target-stack skills plus Prompt Guardrails that only the SME
  guide adds. ("GCP Cloud Run" in the KT document is GCP, not the generic Cloud competency.)
* `prerequisite_order` traces to gaps: same-track modules for confirmed gaps and for unverified requirements the employee
  does not hold, another track's module only for a confirmed gap (listed in `cross_track_module_ids`), plus DS14
  prerequisites. EMP103 = `MOD-PY-301 -> MOD-LANG-302 -> MOD-GCP-303` (16 h, FEASIBLE).
* `weighted_competency_gap_score` is 100 for EMP101-103 because none of their target skills is evidenced in the synthetic
  data; it will discriminate on richer data.

## Known limits (stated honestly)

* The read boundary is an in-process guard (Member 3's documented limit); production needs database/OS permissions.
* `FEATURE_PIPELINE` can read HR-restricted interview notes because it converts them to aggregate numbers only.
  Whether a machine role should see them is a policy decision for Member 3 / HR governance.
* Reconciliation rows derived from undated structured config (DS12 stack assignments) have no effective time and are kept.
* The parity audit covers two stores in one process; it does not cover cross-language or cross-host serving.
* Event refresh reads the DS23 events from the data (governed schedule reads), evaluates each one on the day it takes
  effect, and compares the same as-of **with and without** that event id (the event may already be in Silver). EMP101:
  baseline plan 6.0 h/week; on 2026-12-14 the DS21 sprint crunch alone leaves 2.0 h/week and the DS23 change makes it
  1.5 h/week (+0.17 weeks). Events that ended before the as-of are skipped and reported.

## Reading features (Member 5, UI)

```python
from src.feature_engineering import GovernedFeatureAccess
features = GovernedFeatureAccess.for_project(app.access, root)    # app = build_secured_application(root)
record = features.get_features(identity, "EMP102")               # latest (online); AccessDenied (audited) if not allowed
snapshot = features.get_features_as_of(identity, "EMP102", "2026-12-07T09:00:00Z")   # point in time (offline)
```

The method names differ from the raw store's on purpose: a `get_online_features(` / `get_offline_features(` call
outside `src/feature_engineering/` is a direct store read and fails `tests/test_member4_governed_reads.py`.
The caller needs learning-plan access to the employee. Values computed from interview notes or appraisals
(`feedback_strength_score`, `feedback_improvement_severity`, `promotion_readiness_gap_score`) are returned as `None` with
`WITHHELD_FOR_ROLE:<field>` in `readiness_flags` unless the caller may read those inputs (manager of the employee, admin).
Member 3's erasure and retention cover the feature store (`storage/feature_store`).
