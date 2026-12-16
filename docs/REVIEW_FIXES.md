# Code review fixes (Members 1-4)

Each finding from the review was reproduced, fixed, and pinned with a regression test that fails on the old code.
Test files added: `tests/test_python_compat.py`, `tests/test_member2_review_fixes.py`,
`tests/test_member3_review_fixes.py`, `tests/test_member4_review_fixes.py` (plus updates to existing tests where they had
pinned the old behaviour).

## High

| # | Finding | Fix | Regression test |
|---|---|---|---|
| 1 | `src/run_pipeline.py` used `f"{"Owner"}"`-style f-strings: SyntaxError on Python 3.11, the flow crashed and pytest aborted at collection. | Single quotes inside the two f-strings. README now states Python 3.11+. | `test_python_compat.py` (tokenizer scan of every file) |
| 2 | Correcting data and rolling the correction back failed the flow permanently (`offline_online_parity`): the offline lookup preferred the first-computed snapshot. | `offline_snapshot_pointer` table: every save (also of an existing, identical snapshot) makes it the current one; lookups and the training frame use the pointer; optional `dataset_version` filter; old stores are back-filled. | `test_flow_survives_a_data_correction_and_its_rollback`, `test_offline_lookup_follows_the_latest_save_not_the_first_computation` |
| 3 | Point-in-time gaps: DS12 rows lost `event_timestamp` in Silver (PoC visible before it existed); the profile and target JD were never time-filtered (a later profile turned a backtest into 0 gaps); undated rows were kept. | Silver keeps `event_timestamp` for DS09/DS12 and `source_event_timestamp` on reconciliations; the guard fails closed on undated temporal rows; JD used only once published and in force; a profile recorded after the cut-off raises `PointInTimeUnavailableError` (batch reports `POINT_IN_TIME_UNAVAILABLE`); the leakage audit now perturbs these paths. | `test_a_future_dated_poc_assignment_is_invisible_at_an_earlier_cut_off`, `test_a_profile_recorded_after_the_cut_off_is_refused_not_used`, `test_a_jd_version_not_yet_in_force_is_not_used`, `test_undated_temporal_rows_are_dropped_and_rejected_in_strict_mode`, `test_leakage_audit_now_probes_profile_assignment_jd_and_undated_paths` |
| 4 | Reconciler matched substrings ("storage" -> LangChain, "digital" -> Git, "HTML" -> ML) and "GCP Cloud Run" also produced generic Cloud, which put the 8 h promotion module MOD-CLOUD-201 into EMP103's PoC plan (FEASIBLE -> AT_RISK). A test pinned the bug. | Whole-token, longest-phrase-first matching. EMP103 now: Python -> LangChain -> GCP, 16 h, FEASIBLE. | `test_skill_extraction_matches_whole_words_longest_phrase_first`, updated `test_poc_shift_features_match_the_source_data` |
| 5 | Plan modules did not trace to gaps: unsaid / brief skills selected modules even when the employee already held the skill, and any skill could pull another track's module silently. | Modules only for confirmed gaps and for unverified requirements the employee does not hold; another track's module only for a confirmed gap, listed in the new `cross_track_module_ids`; gaps with no module listed in the new `uncovered_gap_skills`; `unknown_skill_ids` now lists the unverified requirements (it was always empty). | `test_skills_already_held_never_select_a_module`, `test_every_selected_module_covers_a_gap_or_is_a_prerequisite`, `test_unverified_brief_skills_never_pull_a_module_from_another_track`, `test_a_formal_gap_may_borrow_another_tracks_module_but_it_is_flagged`, `test_unknown_skill_ids_lists_unverified_week1_requirements` |

## Medium

| # | Finding | Fix | Regression test |
|---|---|---|---|
| 6 | A quarantined catalogue record (e.g. a duplicated DS14 id) silently changed plans (EMP101 became Docker -> Git -> ML) while the flow passed. | DS14 is a mandatory source; the governance checkpoint fails when any DS03/DS04/DS13/DS14/DS15 record is quarantined (`catalogue_quarantined_records`). | `test_a_quarantined_prerequisite_row_stops_the_flow_before_features` |
| 7 | Case 4's "missing JD version" was never detected (the record labelled itself `MALFORMED`, which skipped journey rules); a promotion `current_role_id` or PoC target could point nowhere; Case 2 had no current-role JD. | `MALFORMED` removed from valid scenarios, EMP104 relabelled ONBOARDING (now also `MISSING_SOURCE_VERSION`); new `CURRENT_ROLE_JD_NOT_FOUND` and `POC_TARGET_ASSIGNMENT_NOT_FOUND`; JD-SWE-L2 added to DS03. | `test_case4_missing_jd_version_is_detected_on_its_own`, `test_a_record_cannot_label_itself_malformed_to_skip_journey_rules`, `test_promotion_current_role_must_exist_in_the_jd_catalogue`, `test_poc_target_must_reference_a_known_brief_or_assignment` |
| 8 | Promotion-readiness notes (DS26), mentor assessments (DS10) and resumes (DS02) were readable by the employee / any L&D partner through document search and reconciliations, unlike `promotion_data`. | `DOCUMENT_SOURCE_ROLES` policy applied to `search_documents` and `get_reconciliations` (audited); new checkpoint probes for every live employee. | `test_promotion_notes_do_not_leak_through_search_or_reconciliations`, `test_the_employees_manager_and_admin_still_see_promotion_notes`, checkpoint probe tests |
| 9 | The feature store was outside governance: erasure left an employee's features, retention ignored them, reads had no role check. | Erasure covers offline snapshots, pointers, Parquet files, online vectors and Member 4 logs; `FEATURE_STORE_SNAPSHOTS` retention; `GovernedFeatureAccess` for consumers (RBAC + withholding of values derived from interview/appraisal data); architecture test forbids direct feature-store reads outside Member 4. | `test_erasure_reaches_the_feature_store_and_member4_logs`, `test_retention_expires_old_feature_snapshots`, `test_governed_feature_reads_apply_rbac_and_withhold_derived_restricted_fields`, `test_only_member4_reads_the_feature_store_directly` |
| 10 | The "event-driven" stage replayed a hard-coded event 8 days after any as-of; the event was already in the baseline, so its own effect was 0 and "6.0 -> 6.0" still passed. | Events are read from DS23 through governed reads, evaluated on the day they take effect, and compared with vs without the event at the same as-of. EMP101: 2.0 -> 1.5 h/week on 2026-12-14 (+0.17 weeks); ended events are skipped and reported. | `test_schedule_event_changes_capacity_but_not_competency`, `test_refresh_happens_when_the_ds23_event_takes_effect`, `test_events_that_already_ended_are_skipped_not_reported_as_a_change` |
| 11 | OLTP store (Member 5's base): `save_plan` overwrote plans and failed with a FOREIGN KEY error after a recalculation; recalculations overwrote dates with no history; a re-delivered event reset APPLIED to RECEIVED; no lineage columns. | Versioned plans with `plan_version_snapshots`; refusals via `PlanVersionConflict` / `ScheduleEventConflict`; events applied once; `restore_plan_version` (rollback as a new, re-approvable version); `feature_id`, `feature_version`, `rule_version`, `lineage_id` columns (existing databases migrated in place); `get_plan_history` sealed and governed. | `test_a_plan_can_be_revised_after_a_schedule_recalculation`, `test_a_version_is_never_silently_overwritten`, `test_a_redelivered_event_is_idempotent`, `test_a_revision_from_a_stale_version_is_refused`, `test_rollback_restores_an_earlier_version_as_a_new_reapprovable_version`, `test_an_existing_database_is_migrated_in_place`, `test_plan_history_is_governed_like_the_plan` |

## Low / documentation

| Finding | Fix | Test |
|---|---|---|
| OLAP "point-in-time" snapshots were stamped with the wall clock and built from all data (0 rows at the flow's as-of). | Stamped with the run's as-of, built only from records known by then, one snapshot per as-of. | `test_olap_snapshots_are_stamped_with_the_cut_off_and_only_use_known_records` |
| A decided human review still flagged the employee as pending. | Checkpoint uses `ReviewQueue.pending_employee_ids()`. | `test_a_decided_review_no_longer_flags_the_employee` |
| Silver lineage pointed at the source id and the employee id instead of the Silver table and row. | `SOURCE_TO_SILVER` mapping (e.g. `feedback_records` / `FB-INT-EMP101`). | `test_lineage_points_at_the_real_silver_table_and_row` |
| Unknown schedule capacity was coerced to 0.0 h/week in Silver. | Such rows are never loaded (the gate already quarantines them). | `test_unknown_capacity_is_never_loaded_as_zero_hours` |
| `transformation_hash` did not cover Member 2's embedding used by a feature. | Embedding function, tokenizer, dimension and scenario map are hashed. | `test_transformation_hash_covers_member2_embedding` |
| The plain `pytest` command (and VS Code's Testing panel) failed with `No module named 'src'`; only `python -m pytest` worked. | `pytest.ini` (`pythonpath = .`, `testpaths = tests`); local `.vscode/` settings and run configurations shipped in the zip (git-ignored). | verified: `pytest` -> 419 passed (3.13), 418 + 1 skipped (3.11) |
| Every flow run injected a fake DS20 outage and a corrupt feed. | Opt-in: `python -m src.run_pipeline --demo-failures`. | `test_normal_flow_runs_are_clean_and_failure_injection_is_opt_in` |
| `demo_member2` used a stub gate (hard-coded EMP104, unscrubbed data into shared storage). | Uses the real Member 3 gate. | `test_member2_demo_uses_the_real_gate` |
| Stale docs: Member 4 "not in this repository", wrong paths, Prefect/Pydantic/Streamlit listed as in use, old test count, CONOPS personas / run-mode examples. | README, LLD, system architecture, project layout, storage, handoff, CONOPS, Member 3/4 READMEs and the architecture diagram updated; Prefect removed from `requirements.txt` (planned for Task 6). | - |

## Behaviour changes to know about

* EMP103's plan is `MOD-PY-301 -> MOD-LANG-302 -> MOD-GCP-303` (16 h, FEASIBLE); `workstack_poc_delta_count` is 4.
* EMP104 is labelled ONBOARDING in DS01; its quarantine codes now include `MISSING_SOURCE_VERSION`.
* DS03 has 5 JDs (JD-SWE-L2 added), so Bronze has 79 records and the vector index 23 chunks.
* The flow's stage 5 reports the event evaluated on 2026-12-14 (not 2026-12-15) and `weekly_hours_without_event`.
* Normal flow runs have 0 DLQ events; use `--demo-failures` for the error-handling demo.
* `OLTPOperationalStore.save_plan` returns the saved version and refuses to overwrite one; `save_schedule_event` returns
  `"NEW"` / `"DUPLICATE"`; `save_recalculated_timeline` needs `from_version` = current version.
* Consumers read features through `GovernedFeatureAccess.for_project(access, root)` with `get_features` /
  `get_features_as_of` (named differently from the raw store's methods so the architecture guard can tell them apart;
  the first version reused the store's names, so correct Member 5 code would have failed the guard). `api.get_features`
  stays as an internal machine helper.

## Deliberately not changed

* Silver stays a current-snapshot layer (quarantine recovery depends on it); history is in Bronze, OLAP and the feature store.
* The read boundary and `GovernedFeatureAccess` are in-process controls; production still needs database / OS permissions
  and a real identity provider.
* The unstructured reconciler is still keyword-based (now whole-word); it is not NLP.
* `evidence/member3/` predates these fixes; fresh evidence is in `evidence/pipeline/` and `evidence/member4/`.
