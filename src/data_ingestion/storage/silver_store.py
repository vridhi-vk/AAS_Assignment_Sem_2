"""
Silver Layer Storage (Pandas + Apache Parquet):
Implements the canonical common schema defined in `schemas/common_schema_dictionary.json`
and `schemas/silver_schema.sql` across all 27 sources (DS01..DS27).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.data_ingestion.ingestion.unstructured_reconciler import UnstructuredReconciler
from src.data_ingestion.storage.validation_contract import BronzeRecord, ValidationDecision
from src.data_ingestion.utils.audit_logger import utc_now_iso

SILVER_TABLES = {
    "dataset_versions",
    "record_lineage",
    "employees",
    "job_descriptions",
    "competency_matrix",
    "feedback_records",
    "appraisals",
    "project_delivery_history",
    "tech_stack_assignments",
    "learning_modules",
    "evaluation_rubric_templates",
    "sme_reviewer_directory",
    "historical_assessment_results",
    "schedule_signals",
    "unstructured_documents",
    "unsaid_and_poc_reconciliations",
}


# Where each source's accepted records land in Silver, and the key that identifies the row there (record_lineage).
SOURCE_TO_SILVER: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "DS01": ("employees", ("employee_id",)),
    "DS03": ("job_descriptions", ("jd_id", "jd_version")),
    "DS04": ("competency_matrix", ("matrix_id",)),
    "DS05": ("feedback_records", ("record_id",)),
    "DS07": ("appraisals", ("record_id",)),
    "DS08": ("feedback_records", ("record_id",)),
    "DS09": ("project_delivery_history", ("delivery_id",)),
    "DS12": ("tech_stack_assignments", ("stack_assignment_id",)),
    "DS13": ("learning_modules", ("module_id",)),
    "DS14": ("learning_modules", ("module_id",)),          # prerequisites are merged into the module row
    "DS15": ("evaluation_rubric_templates", ("rubric_id",)),
    "DS16": ("sme_reviewer_directory", ("sme_id",)),
    "DS17": ("historical_assessment_results", ("assessment_id",)),
    **{sid: ("schedule_signals", ("record_id",)) for sid in ("DS18", "DS19", "DS20", "DS21", "DS22", "DS23")},
    **{sid: ("unstructured_documents", ("doc_id",))
       for sid in ("DS02", "DS06", "DS10", "DS11", "DS24", "DS25", "DS26", "DS27")},
}


def _silver_location(source_id: str, payload: Dict[str, Any], fallback_id: str) -> Tuple[str, str]:
    """(silver table, row key) for an accepted record; unknown sources keep their source id and record id."""
    table, key_cols = SOURCE_TO_SILVER.get(source_id, (source_id, ()))
    values = [str(payload.get(c)) for c in key_cols if payload.get(c) is not None]
    return table, ("@".join(values) if values and len(values) == len(key_cols) else fallback_id)


def _split_pipe_or_list(val: Any) -> List[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return []
    return [x.strip() for x in str(val).split("|") if x.strip()]


class SilverStore:
    """
    Manages Pandas-processed Silver DataFrames stored as Parquet files.

    Silver is the CURRENT validated snapshot (each run replaces the tables; ``dataset_versions`` names the run that
    produced it, which quarantine recovery relies on). History lives elsewhere: immutable Bronze run partitions (replay
    any run), OLAP point-in-time competency snapshots and the Member 4 offline feature snapshots.
    """

    def __init__(self, silver_dir: Path, schema_sql_path: Optional[Path] = None) -> None:
        self.silver_dir = silver_dir
        self.parquet_dir = self.silver_dir / "parquet"
        self.parquet_dir.mkdir(parents=True, exist_ok=True)
        self.schema_sql_path = schema_sql_path

    def _table_path(self, table_name: str) -> Path:
        if table_name not in SILVER_TABLES:
            raise ValueError(f"Unsupported Silver table: {table_name}")
        return self.parquet_dir / f"{table_name}.parquet"

    def _write_df(self, table_name: str, rows: List[Dict[str, Any]], pk_cols: Optional[List[str]] = None) -> int:
        df = pd.DataFrame(rows)
        if not df.empty and pk_cols:
            df = df.drop_duplicates(subset=pk_cols, keep="last").reset_index(drop=True)
        df.to_parquet(self._table_path(table_name), engine="pyarrow", index=False)
        return len(df)

    def load_validated_batch(
        self,
        validated_items: List[Tuple[BronzeRecord, ValidationDecision]],
        dataset_version: str,
        run_id: str,
        manifest_hash: str,
    ) -> Dict[str, int]:
        now = utc_now_iso()
        counts: Dict[str, int] = {}

        accepted_by_sid: Dict[str, List[Tuple[BronzeRecord, ValidationDecision]]] = {}
        for rec, dec in validated_items:
            if dec.status != "QUARANTINE":
                accepted_by_sid.setdefault(rec.source_id, []).append((rec, dec))

        # 0. Dataset Version & Record Lineage (Section 7 mandatory provenance)
        self._write_df(
            "dataset_versions",
            [
                {
                    "dataset_version": dataset_version,
                    "created_at": now,
                    "ingestion_run_id": run_id,
                    "source_manifest_hash": manifest_hash,
                    "notes": "Member 2 validated Silver Parquet snapshot (DS01..DS27)",
                }
            ],
            pk_cols=["dataset_version"],
        )

        lineage_rows: List[Dict[str, Any]] = []
        for idx, (rec, dec) in enumerate(validated_items, start=1):
            p = dec.scrubbed_payload
            silver_table, silver_rec_id = _silver_location(rec.source_id, p, rec.record_id)
            lineage_rows.append(
                {
                    "lineage_id": f"LIN-{run_id}-{idx:04d}",
                    "bronze_record_id": rec.bronze_record_id,
                    "silver_table": silver_table if dec.status != "QUARANTINE" else "QUARANTINE",
                    "silver_record_id": silver_rec_id,
                    "employee_id": rec.employee_id,
                    "source_id": rec.source_id,
                    "source_type": rec.source_type,
                    "original_source_ref": rec.original_source_ref,
                    "source_version": rec.source_version,
                    "source_owner": rec.source_owner,
                    "ingestion_mode": rec.ingestion_mode,
                    "event_timestamp": rec.event_timestamp,
                    "ingestion_timestamp": rec.ingestion_timestamp,
                    "sensitivity_classification": rec.sensitivity_classification,
                    "validation_status": dec.status,
                    "payload_hash_sha256": rec.payload_hash_sha256,
                    "pii_masked_fields": json.dumps(dec.pii_masked_fields),
                    "dataset_version": dataset_version,
                    "processed_at": now,
                }
            )
        self._write_df("record_lineage", lineage_rows, pk_cols=["lineage_id"])

        # DS01: Employees
        emp_rows: List[Dict[str, Any]] = []
        employees_map: Dict[str, Dict[str, Any]] = {}
        for rec, dec in accepted_by_sid.get("DS01", []):
            p = dec.scrubbed_payload
            wlh = p.get("weekly_learning_hours")
            emp_rows.append(
                {
                    "employee_id": p["employee_id"],
                    "display_name": p["display_name"],
                    "scenario_type": p["scenario_type"],
                    "current_role": p["current_role"],
                    "target_role": p["target_role"],
                    "current_role_id": p.get("current_role_id"),
                    "target_role_id": p.get("target_role_id"),
                    "existing_skills_json": json.dumps(_split_pipe_or_list(p.get("existing_skills"))),
                    "required_skills_json": json.dumps(_split_pipe_or_list(p.get("required_skills"))),
                    "weekly_learning_hours": float(wlh) if wlh is not None and not pd.isna(wlh) else None,
                    "department": p["department"],
                    "shift_pattern": p.get("shift_pattern", "DAY_GENERAL"),
                    "hire_date": p.get("hire_date"),
                    "manager_id": p.get("manager_id"),
                    "source_id": rec.source_id,
                    "source_version": rec.source_version,
                    "event_timestamp": rec.event_timestamp,
                    "ingestion_timestamp": rec.ingestion_timestamp,
                    "sensitivity_classification": rec.sensitivity_classification,
                    "validation_status": dec.status,
                    "dataset_version": dataset_version,
                }
            )
            employees_map[p["employee_id"]] = p
        counts["employees"] = self._write_df("employees", emp_rows, pk_cols=["employee_id"])
        valid_emp_ids = set(employees_map.keys())

        # DS03: Job Descriptions
        jd_rows: List[Dict[str, Any]] = []
        jds_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for rec, dec in accepted_by_sid.get("DS03", []):
            p = dec.scrubbed_payload
            jd_rows.append(
                {
                    "jd_id": p["jd_id"],
                    "jd_version": p["jd_version"],
                    "role_title": p["role_title"],
                    "role_level": p["role_level"],
                    "department": p["department"],
                    "is_active": 1 if p.get("is_active", True) else 0,
                    "required_skills_json": json.dumps(p["required_skills"]),
                    "responsibilities_json": json.dumps(p.get("responsibilities", [])),
                    "effective_from": p["effective_from"],
                    "source_id": rec.source_id,
                    "source_version": rec.source_version,
                    "event_timestamp": rec.event_timestamp,
                    "ingestion_timestamp": rec.ingestion_timestamp,
                    "dataset_version": dataset_version,
                }
            )
            jds_map[(p["jd_id"], p["jd_version"])] = p
        counts["job_descriptions"] = self._write_df("job_descriptions", jd_rows, pk_cols=["jd_id", "jd_version"])

        # DS04: Competency Matrix
        mat_rows = [
            {
                "matrix_id": dec.scrubbed_payload["matrix_id"],
                "jd_id": dec.scrubbed_payload["jd_id"],
                "jd_version": dec.scrubbed_payload["jd_version"],
                "competency_name": dec.scrubbed_payload["competency_name"],
                "required_level": int(dec.scrubbed_payload["required_level"]),
                "weight": float(dec.scrubbed_payload["weight"]),
                "source_id": rec.source_id,
                "source_version": rec.source_version,
                "dataset_version": dataset_version,
            }
            for rec, dec in accepted_by_sid.get("DS04", [])
        ]
        counts["competency_matrix"] = self._write_df("competency_matrix", mat_rows, pk_cols=["matrix_id"])

        # DS05 + DS08: Feedback Records (Interview + 360)
        fb_rows: List[Dict[str, Any]] = []
        for sid in ("DS05", "DS08"):
            for rec, dec in accepted_by_sid.get(sid, []):
                p = dec.scrubbed_payload
                if p.get("employee_id") not in valid_emp_ids:
                    continue
                fb_rows.append(
                    {
                        "feedback_id": p["record_id"],
                        "employee_id": p["employee_id"],
                        "source_id": rec.source_id,
                        "feedback_type": p["feedback_type"],
                        "author_role": p["author_role"],
                        "visibility_scope": p["visibility_scope"],
                        "overall_rating": float(p["overall_rating"]) if p.get("overall_rating") is not None else None,
                        "positives_json": json.dumps(p.get("positives", [])),
                        "improvement_areas_json": json.dumps(p.get("improvement_areas", [])),
                        "raw_notes": p["raw_notes"],
                        "event_timestamp": rec.event_timestamp,
                        "ingestion_timestamp": rec.ingestion_timestamp,
                        "sensitivity_classification": rec.sensitivity_classification,
                        "validation_status": dec.status,
                        "dataset_version": dataset_version,
                    }
                )
        counts["feedback_records"] = self._write_df("feedback_records", fb_rows, pk_cols=["feedback_id"])

        # DS07: Appraisals
        apr_rows = [
            {
                "appraisal_id": dec.scrubbed_payload["record_id"],
                "employee_id": dec.scrubbed_payload["employee_id"],
                "cycle_name": dec.scrubbed_payload["cycle_name"],
                "appraisal_rating": float(dec.scrubbed_payload["appraisal_rating"]),
                "promotion_nominated": 1 if dec.scrubbed_payload.get("promotion_nominated") else 0,
                "development_gaps_json": json.dumps(dec.scrubbed_payload.get("development_gaps", [])),
                "reviewer_comments": dec.scrubbed_payload.get("reviewer_comments", ""),
                "event_timestamp": rec.event_timestamp,
                "ingestion_timestamp": rec.ingestion_timestamp,
                "dataset_version": dataset_version,
            }
            for rec, dec in accepted_by_sid.get("DS07", [])
            if dec.scrubbed_payload.get("employee_id") in valid_emp_ids
        ]
        counts["appraisals"] = self._write_df("appraisals", apr_rows, pk_cols=["appraisal_id"])

        # DS09: Project Delivery History
        del_rows = [
            {
                "delivery_id": dec.scrubbed_payload["delivery_id"],
                "employee_id": dec.scrubbed_payload["employee_id"],
                "project_name": dec.scrubbed_payload["project_name"],
                "role_in_project": dec.scrubbed_payload["role_in_project"],
                "tech_stack_used": dec.scrubbed_payload["tech_stack_used"],
                "delivery_outcome": dec.scrubbed_payload["delivery_outcome"],
                "completed_date": dec.scrubbed_payload["completed_date"],
                "source_id": rec.source_id,
                "event_timestamp": rec.event_timestamp,
                "dataset_version": dataset_version,
            }
            for rec, dec in accepted_by_sid.get("DS09", [])
            if dec.scrubbed_payload.get("employee_id") in valid_emp_ids
        ]
        counts["project_delivery_history"] = self._write_df("project_delivery_history", del_rows, pk_cols=["delivery_id"])

        # DS12: Tech Stack Assignments
        stk_rows: List[Dict[str, Any]] = []
        stk_list: List[Dict[str, Any]] = []
        for rec, dec in accepted_by_sid.get("DS12", []):
            p = dec.scrubbed_payload
            if p.get("employee_id") not in valid_emp_ids:
                continue
            stk_rows.append(
                {
                    "stack_assignment_id": p["stack_assignment_id"],
                    "employee_id": p["employee_id"],
                    "assignment_name": p["assignment_name"],
                    "current_stack_json": json.dumps(p["current_stack"]),
                    "target_stack_json": json.dumps(p["target_stack"]),
                    "ramp_up_urgency": p["ramp_up_urgency"],
                    "target_delivery_date": p["target_delivery_date"],
                    "source_id": rec.source_id,
                    # Effective time of the assignment: without it the feature pipeline's point-in-time guard
                    # cannot tell whether the assignment existed at a backtest cut-off.
                    "event_timestamp": rec.event_timestamp,
                    "dataset_version": dataset_version,
                }
            )
            p_copy = dict(p)
            p_copy["_original_source_ref"] = rec.original_source_ref
            p_copy["_event_timestamp"] = rec.event_timestamp
            stk_list.append(p_copy)
        counts["tech_stack_assignments"] = self._write_df("tech_stack_assignments", stk_rows, pk_cols=["stack_assignment_id"])

        # DS13 + DS14: Learning Modules merged with Prerequisites using Pandas
        prereq_map = {
            dec.scrubbed_payload["module_id"]: dec.scrubbed_payload.get("prerequisites", [])
            for _rec, dec in accepted_by_sid.get("DS14", [])
        }
        mod_rows = [
            {
                "module_id": dec.scrubbed_payload["module_id"],
                "module_title": dec.scrubbed_payload["module_title"],
                "catalog_version": dec.scrubbed_payload["catalog_version"],
                "domain": dec.scrubbed_payload["domain"],
                "skills_covered_json": json.dumps(_split_pipe_or_list(dec.scrubbed_payload.get("skills_covered"))),
                "prerequisites_json": json.dumps(prereq_map.get(dec.scrubbed_payload["module_id"], [])),
                "estimated_hours": float(dec.scrubbed_payload["estimated_hours"]),
                "modality": dec.scrubbed_payload["modality"],
                "target_scenarios_json": json.dumps(_split_pipe_or_list(dec.scrubbed_payload.get("target_scenarios"))),
                "dataset_version": dataset_version,
            }
            for _rec, dec in accepted_by_sid.get("DS13", [])
        ]
        counts["learning_modules"] = self._write_df("learning_modules", mod_rows, pk_cols=["module_id"])

        # DS15: Evaluation Rubric Templates
        rub_rows = [
            {
                "rubric_id": dec.scrubbed_payload["rubric_id"],
                "module_id": dec.scrubbed_payload["module_id"],
                "rubric_version": dec.scrubbed_payload["rubric_version"],
                "practical_task_title": dec.scrubbed_payload["practical_task_title"],
                "practical_task_spec": dec.scrubbed_payload["practical_task_spec"],
                "pass_threshold_score": float(dec.scrubbed_payload["pass_threshold_score"]),
                "criteria_json": json.dumps(dec.scrubbed_payload["criteria"]),
                "designated_reviewer_role": dec.scrubbed_payload["designated_reviewer_role"],
                "dataset_version": dataset_version,
            }
            for _rec, dec in accepted_by_sid.get("DS15", [])
        ]
        counts["evaluation_rubric_templates"] = self._write_df("evaluation_rubric_templates", rub_rows, pk_cols=["rubric_id"])

        # DS16: SME Reviewer Directory
        sme_rows = [
            {
                "sme_id": dec.scrubbed_payload["sme_id"],
                "display_name": dec.scrubbed_payload["display_name"],
                "specialty_domain": dec.scrubbed_payload["specialty_domain"],
                "department": dec.scrubbed_payload["department"],
                "reviewer_role": dec.scrubbed_payload.get("reviewer_role") or "SME_ASSESSOR",
                "dataset_version": dataset_version,
            }
            for _rec, dec in accepted_by_sid.get("DS16", [])
        ]
        counts["sme_reviewer_directory"] = self._write_df("sme_reviewer_directory", sme_rows, pk_cols=["sme_id"])

        # DS17: Historical Assessment Results
        his_rows = [
            {
                "assessment_id": dec.scrubbed_payload["assessment_id"],
                "employee_id": dec.scrubbed_payload["employee_id"],
                "module_id": dec.scrubbed_payload["module_id"],
                "pre_score": float(dec.scrubbed_payload["pre_score"]),
                "post_score": float(dec.scrubbed_payload["post_score"]),
                "passed": int(dec.scrubbed_payload["passed"]),
                "sme_id": dec.scrubbed_payload["sme_id"],
                "assessed_at": dec.scrubbed_payload["assessed_at"],
                "dataset_version": dataset_version,
            }
            for _rec, dec in accepted_by_sid.get("DS17", [])
            if dec.scrubbed_payload.get("employee_id") in valid_emp_ids
        ]
        counts["historical_assessment_results"] = self._write_df("historical_assessment_results", his_rows, pk_cols=["assessment_id"])

        # DS18..DS23: Schedule Signals
        sch_rows: List[Dict[str, Any]] = []
        for sid in ("DS18", "DS19", "DS20", "DS21", "DS22", "DS23"):
            for rec, dec in accepted_by_sid.get(sid, []):
                p = dec.scrubbed_payload
                if p.get("employee_id") not in valid_emp_ids:
                    continue
                hrs = p.get("weekly_available_hours")
                if hrs is None or pd.isna(hrs):
                    # The gate quarantines this already; never turn "unknown capacity" into 0 h/week here.
                    continue
                sch_rows.append(
                    {
                        "schedule_event_id": p["record_id"],
                        "employee_id": p["employee_id"],
                        "source_id": rec.source_id,
                        "event_type": p["event_type"],
                        "start_date": p["start_date"],
                        "end_date": p["end_date"],
                        "weekly_available_hours": float(hrs),
                        "load_severity": p["load_severity"],
                        "event_timestamp": rec.event_timestamp,
                        "dataset_version": dataset_version,
                    }
                )
        counts["schedule_signals"] = self._write_df("schedule_signals", sch_rows, pk_cols=["schedule_event_id"])

        # DS02, DS06, DS10, DS11, DS24, DS25, DS26, DS27: Unstructured Documents (TXT)
        doc_rows: List[Dict[str, Any]] = []
        unstructured_list: List[Dict[str, Any]] = []
        for sid in ("DS02", "DS06", "DS10", "DS11", "DS24", "DS25", "DS26", "DS27"):
            for rec, dec in accepted_by_sid.get(sid, []):
                p = dec.scrubbed_payload
                if p.get("employee_id") and p.get("employee_id") not in valid_emp_ids:
                    continue
                row = {
                    "doc_id": p["doc_id"],
                    "employee_id": p.get("employee_id"),
                    "source_id": rec.source_id,
                    "doc_type": rec.source_type,
                    "title": p["title"],
                    "raw_content": p["raw_content"],
                    "original_source_ref": rec.original_source_ref,
                    "source_version": rec.source_version,
                    "event_timestamp": rec.event_timestamp,
                    "sensitivity_classification": rec.sensitivity_classification,
                    "dataset_version": dataset_version,
                }
                doc_rows.append(row)
                unstructured_list.append({**row, "formal_ref": p.get("formal_ref")})
        counts["unstructured_documents"] = self._write_df("unstructured_documents", doc_rows, pk_cols=["doc_id"])

        # Reconcile unstructured expectations & PoC shifts against formal JDs (DS03)
        reconciler = UnstructuredReconciler()
        reconciliations = reconciler.reconcile(
            employees=employees_map,
            jds=jds_map,
            unstructured_docs=unstructured_list,
            tech_stack_shifts=stk_list,
            dataset_version=dataset_version,
        )
        recon_rows = []
        for item in reconciliations:
            d = asdict(item)
            d["inferred_skills_json"] = json.dumps(d.pop("inferred_skills"))
            recon_rows.append(d)
        counts["unsaid_and_poc_reconciliations"] = self._write_df(
            "unsaid_and_poc_reconciliations",
            recon_rows,
            pk_cols=["reconciliation_id"],
        )

        return counts

    def get_dataframe(self, table_name: str) -> pd.DataFrame:
        path = self._table_path(table_name)
        if not path.exists():
            return pd.DataFrame()
        return pd.read_parquet(path, engine="pyarrow")

    def query_table(
        self,
        table_name: str,
        where_clause: str = "",
        params: Tuple[Any, ...] = (),
    ) -> List[Dict[str, Any]]:
        df = self.get_dataframe(table_name)
        if df.empty:
            return []
        if where_clause:
            clauses = [c.strip() for c in where_clause.split("AND")]
            p_idx = 0
            for clause in clauses:
                col, raw_val = [x.strip() for x in clause.split("=", 1)]
                if raw_val == "?":
                    val = params[p_idx]
                    p_idx += 1
                elif raw_val.isdigit():
                    val = int(raw_val)
                else:
                    val = raw_val.strip("'\"")
                df = df[df[col] == val]
        return json.loads(df.to_json(orient="records"))

    def get_employee_bundle(self, employee_id: str) -> Dict[str, Any]:
        emps = self.query_table("employees", "employee_id = ?", (employee_id,))
        if not emps:
            return {}
        emp = emps[0]
        target_jd_id = emp.get("target_role_id") or emp.get("current_role_id")
        return {
            "employee": emp,
            "target_jd": self.query_table("job_descriptions", "jd_id = ? AND is_active = 1", (target_jd_id,)),
            "feedback": self.query_table("feedback_records", "employee_id = ?", (employee_id,)),
            "appraisals": self.query_table("appraisals", "employee_id = ?", (employee_id,)),
            "project_delivery_history": self.query_table("project_delivery_history", "employee_id = ?", (employee_id,)),
            "tech_stack_assignments": self.query_table("tech_stack_assignments", "employee_id = ?", (employee_id,)),
            "unstructured_documents": self.query_table("unstructured_documents", "employee_id = ?", (employee_id,)),
            "schedule_signals": self.query_table("schedule_signals", "employee_id = ?", (employee_id,)),
            "reconciliations": self.query_table("unsaid_and_poc_reconciliations", "employee_id = ?", (employee_id,)),
        }
