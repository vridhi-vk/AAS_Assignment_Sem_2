# Task 6: Versioning, observability and pipeline orchestration

## Orchestration
`python -m src.run_pipeline` runs eight stages in order: preflight, ingestion + quality gate, governance checkpoint,
feature store, schedule-event refresh, plan generation, schedule-event listener, observability. Each stage writes
`STAGE_STARTED` and `STAGE_COMPLETED` / `STAGE_FAILED` to `logs/pipeline_flow.jsonl` (ids, counts and codes only). After a
failure, later stages are `SKIPPED` and the exit code is 1. Transient source failures are retried (2 / 4 / 8 s) in Member 2's
ingestion; validation failures are not retried. The full report is `logs/pipeline_flow_report.json`
(`--save-evidence` also copies it to `evidence/pipeline/`).

Tool choice: a small in-repo stage runner instead of Prefect. It has no server or extra dependency, runs offline and is easy
to test. The stages are plain functions with the signature `(FlowContext) -> dict`, so a Prefect `@flow` could call the same
functions later without changing them. Prefect is not implemented.

## Versioning and rollback
Every run appends one manifest to `storage/observability/run_manifests.jsonl`:

| Field | Meaning |
|---|---|
| `versions.dataset_version` | dataset version passed to the run |
| `versions.feature_version`, `rule_version` | from each plan |
| `versions.config_hash` | hash of `config/metrics_config.yaml` and `schemas/governance_policy.json` |
| `code_commit` | short git SHA, or `unknown` |
| `plans` | per employee: plan id, schedule version, feature id, feature version, rule version, lineage id, ordered modules |
| `reproducibility_hash` | hash of everything above except run id, timestamps and latencies |

Two runs over the same inputs must give the same hash; `compare_manifests` names the version keys that moved and the
employees whose plans changed. Plans and revisions are versioned in Member 2's OLTP store (plan version = schedule version).
Rollback uses `OLTPOperationalStore.restore_plan_version(plan_id, version, actor_id)`, which writes the older content as a
new audited version; history stays readable through `get_plan_history`. Feature snapshots are immutable in Member 4's store.
Prompts and models are not used, so `prompt_version` and `model_id` are null in the lineage.

## Monitoring and drift triggers
`config/metrics_config.yaml` section `drift` holds the thresholds. A fired trigger is only reported (`auto_release` is
always false); a person investigates and approves any change before it is released.

| Trigger | Fires when | Action |
|---|---|---|
| `DEFINITION_VERSION_CHANGE` | dataset, feature, rule or config version differs from the previous run (evolving JDs, changed promotion bars) | review and approve before release |
| `NEW_TECH_STACK_SKILLS` | more than 8 distinct unverified skills across plans (new stacks, PoCs) | extend the catalogue and rubrics after SME review |
| `SCHEDULE_SLIPPAGE` | more than 30 % of plans needed a schedule revision | review capacity assumptions and buffers |
| `RECURRENT_SLIPPAGE` | one employee needed more than 2 revisions | manager and L&D review of workload |
| `PLAN_RELEVANCE_DROP` | reviewer-rated relevance is below 0.90 (value supplied after human review) | investigate features and rule version, retune with approval |

Latency targets (plan 30 s, event 5 s) are enforced by the stages themselves and fail the run when exceeded.
Relevance and per-employee revision counts are inputs the flow does not yet collect, so those two triggers are tested
but not fed by the current run.

## Not produced
The demo video is deferred and not included in this submission. The PDF report is `docs/Architecture_Pipeline_Report.pdf`. Walkthrough: `python -m src.run_pipeline`, then
`python -m scripts.demo_task5_integrated` (quality gate pass vs quarantine, plans for EMP101-103, EMP104 without a plan, the
EMP101 schedule event producing a revision that applies only after approval).
