# Reproducibility Guide

How to reproduce the install, tests, demos and report from a clean checkout.

## Environment

- Shell: Windows PowerShell 5.1 (commands below are PowerShell).
- Verified interpreter: **Python 3.14.1**. The earlier README statement "tested on 3.11 and 3.13" has not been re-verified in this phase.
- Dependencies:
  - `requirements.txt`: version ranges (the intended dependency contract).
  - `requirements-lock.txt`: exact versions from the verified venv (`pip freeze`, 155 packages). Use this for reproduction.

## Steps

Run from the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-lock.txt
python -m pytest -q                      # about 270 s; expect 473 passed
python -m src.run_pipeline               # 8-stage pipeline run
python -m scripts.demo_walkthrough       # schedule-change walkthrough (scratch copy of config/schemas)
python -m scripts.demo_drift             # drift scenarios; expect 9/9 PASS
python -m scripts.build_report           # regenerates docs/Architecture_Pipeline_Report.pdf
```

## Expected outputs

| Step | Output |
|---|---|
| `scripts.demo_walkthrough` | `evidence/walkthrough/walkthrough.json`, `evidence/walkthrough/walkthrough.md` |
| `scripts.demo_drift` | `evidence/drift/drift_simulation.json` (`All scenarios passed: True`) |
| `scripts.build_report` | `docs/Architecture_Pipeline_Report.pdf` |
| `pytest` | Results recorded in `evidence/pipeline/pytest_results.txt` when regenerated |

The walkthrough expects an injected failure at `schedule_event_listener` on its first run, and `success=True` on the replay.

## Notes

- `logs/` and `storage/` are untracked and regenerated on each run. Do not commit them.
- Draft plans are idempotent. `create_draft_plan` returns the stored plan when `plan_id` and `plan_version` already exist, so changed reviewer or rubric inputs do not reach existing drafts. After such a change, back up `storage/plan_engine/plan_state.db` and `storage/oltp/oltp_operational.db`, delete only the draft rows (`approval_status='draft'` in the ledger; the matching `active_learning_plans`, `plan_module_items`, `module_evaluation_criteria` and `plan_version_snapshots` rows in OLTP), then re-run `python -m src.run_pipeline`. Only do this when no plan is approved or has schedule revisions.
- Verified on Windows PowerShell 5.1 with Python 3.14.1: full pytest run recorded as 473 passed in 268.83 s (see `evidence/pipeline/pytest_results.txt`).
- The walkthrough runs on a scratch copy of `config/` and `schemas/`, so it does not change the source files.
- Demo data is synthetic.
- Do not overwrite committed evidence unless the regenerated output is intended to replace it.

## Clean-environment check

Verified on Windows PowerShell 5.1:

1. Created a new venv under `%TEMP%` and ran `pip install -r requirements-lock.txt`. Exit code 0, Python 3.14.1.
2. `pip check` reported no broken requirements.
3. `python -m scripts.demo_drift` passed all 9 scenarios (`All scenarios passed: True`).

Not yet run in the clean venv: the full pytest suite (about 230 s) and the walkthrough. Both were run in the working venv only.
