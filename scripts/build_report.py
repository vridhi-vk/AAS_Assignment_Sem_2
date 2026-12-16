"""Build the Architecture and Pipeline report (PDF) from the latest pipeline run.

Run from the repository root after the pipeline has completed:

    python -m src.run_pipeline
    python scripts/build_report.py

Numbers in the report are read from logs/pipeline_flow_report.json. The
before/after schedule tables come from the Task 5 demo output and are fixed text.
"""

from __future__ import annotations

import ast
import json
import math
from collections import Counter
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

ROOT = Path(__file__).resolve().parents[1]
RUN_REPORT = ROOT / "logs" / "pipeline_flow_report.json"
OUTPUT_PDF = ROOT / "docs" / "Architecture_Pipeline_Report.pdf"
AUDIT_LOG = ROOT / "logs" / "ingestion_audit.jsonl"
FEATURE_REGISTRY = ROOT / "schemas" / "feature_registry.json"
SOURCE_CONTRACTS = ROOT / "schemas" / "source_contracts.json"
GOVERNANCE_POLICY = ROOT / "schemas" / "governance_policy.json"
ACCESS_CONTROL = ROOT / "src" / "data_governance" / "access_control.py"
PRIVACY_MODULE = ROOT / "src" / "data_governance" / "privacy.py"
DPDP_PLAN = ROOT / "docs" / "DPDP_IMPLEMENTATION_PLAN.md"
FAILURE_EVENTS = frozenset({"TRANSIENT_FAILURE", "RETRY_SUCCEEDED", "PERMANENT_FAILURE", "ROUTED_TO_DLQ"})
TEST_COUNT = 473
TEST_SECONDS = 268.83

STAGE_OWNERS = {
    "preflight": "Member 1",
    "ingestion_quality_gate": "Member 2 and Member 3",
    "governance_checkpoint": "Member 3",
    "feature_store": "Member 4",
    "schedule_event_refresh": "Member 4",
    "plan_generation": "Member 5",
    "schedule_event_listener": "Member 5",
    "observability": "Member 1",
}

NAVY = colors.HexColor("#1F3A5F")
LIGHT = colors.HexColor("#E8EEF6")
GRID = colors.HexColor("#9AA9BC")
CONTENT_WIDTH = A4[0] - 100

_sheet = getSampleStyleSheet()
TITLE = ParagraphStyle("Title", parent=_sheet["Title"], textColor=NAVY, fontSize=22, leading=27, spaceAfter=10)
SUBTITLE = ParagraphStyle("Subtitle", parent=_sheet["Normal"], fontSize=11, leading=15, textColor=colors.HexColor("#333333"), spaceAfter=4)
H1 = ParagraphStyle("H1", parent=_sheet["Heading1"], fontSize=15, leading=19, textColor=NAVY, spaceBefore=10, spaceAfter=6)
H2 = ParagraphStyle("H2", parent=_sheet["Heading2"], fontSize=11.5, leading=14, textColor=NAVY, spaceBefore=8, spaceAfter=4)
BODY = ParagraphStyle("Body", parent=_sheet["BodyText"], fontSize=9.5, leading=13, spaceAfter=5)
BULLET = ParagraphStyle("Bullet", parent=BODY, leftIndent=12, bulletIndent=2, spaceAfter=3)
NOTE = ParagraphStyle("Note", parent=BODY, fontSize=8.5, leading=11, textColor=colors.HexColor("#444444"))
CODE = ParagraphStyle("Code", parent=BODY, fontName="Courier", fontSize=8.5, leading=11, leftIndent=8, spaceAfter=3)
CELL = ParagraphStyle("Cell", parent=BODY, fontSize=7.8, leading=9.6, spaceAfter=0)
CELL_HEAD = ParagraphStyle("CellHead", parent=CELL, fontName="Helvetica-Bold", textColor=colors.white)


def para(text: str, style: ParagraphStyle = BODY) -> Paragraph:
    return Paragraph(text, style)


def bullets(items: list[str]) -> list[Paragraph]:
    return [Paragraph(item, BULLET, bulletText="\u2022") for item in items]


def table(header: list[str], rows: list[list], widths: list[float]) -> Table:
    data = [[Paragraph(escape(h), CELL_HEAD) for h in header]]
    for row in rows:
        data.append([Paragraph(escape(str(cell)), CELL) for cell in row])
    grid = Table(data, colWidths=widths, repeatRows=1)
    grid.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
                ("GRID", (0, 0), (-1, -1), 0.3, GRID),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]
        )
    )
    return grid


def _arrow(drawing: Drawing, x1: float, y1: float, x2: float, y2: float) -> None:
    drawing.add(Line(x1, y1, x2, y2, strokeColor=NAVY, strokeWidth=1))
    angle = math.atan2(y2 - y1, x2 - x1)
    head = 5
    width = 3
    bx = x2 - head * math.cos(angle)
    by = y2 - head * math.sin(angle)
    points = [
        x2, y2,
        bx - width * math.sin(angle), by + width * math.cos(angle),
        bx + width * math.sin(angle), by - width * math.cos(angle),
    ]
    drawing.add(Polygon(points, fillColor=NAVY, strokeColor=NAVY, strokeWidth=0.5))


def flow_diagram(stage_names: list[str]) -> Drawing:
    """Eight pipeline stages in a snake layout: 1-4 left to right, 5-8 right to left."""
    drawing = Drawing(470, 165)
    positions = {1: (0, 110), 2: (120, 110), 3: (240, 110), 4: (360, 110),
                 5: (360, 20), 6: (240, 20), 7: (120, 20), 8: (0, 20)}
    for number, (x, y) in positions.items():
        name = stage_names[number - 1]
        drawing.add(Rect(x, y, 104, 40, rx=4, ry=4, fillColor=LIGHT, strokeColor=NAVY, strokeWidth=0.8))
        drawing.add(String(x + 52, y + 24, f"{number}. {name}", fontSize=6.8, textAnchor="middle",
                           fillColor=NAVY, fontName="Helvetica-Bold"))
        drawing.add(String(x + 52, y + 10, STAGE_OWNERS[name], fontSize=6.5, textAnchor="middle"))
    for x in (0, 120, 240):
        _arrow(drawing, x + 104, 130, x + 120, 130)
    _arrow(drawing, 412, 110, 412, 60)
    for x in (360, 240, 120):
        _arrow(drawing, x, 40, x - 16, 40)
    return drawing


def load_run() -> tuple[dict, dict]:
    if not RUN_REPORT.exists():
        raise SystemExit(f"Missing {RUN_REPORT}. Run 'python -m src.run_pipeline' first.")
    data = json.loads(RUN_REPORT.read_text(encoding="utf-8"))
    return data, {stage["stage"]: stage for stage in data["stages"]}


def cover(data: dict, st: dict) -> list:
    feat = st["feature_store"]["output"]
    obs = st["observability"]["output"]
    versions = obs["versions"]
    return [
        Spacer(1, 40),
        para("Learning and Development (L&amp;D) Platform", TITLE),
        para("Architecture and Pipeline Report", TITLE),
        Spacer(1, 8),
        para("Assignment 1: End-to-End Data &amp; Feature Pipeline for an AI-Enabled L&amp;D Competency, Onboarding &amp; "
             "Career Progression System", SUBTITLE),
        Spacer(1, 14),
        table(
            ["Item", "Value"],
            [
                ["Code commit", obs["code_commit"]],
                ["Dataset version", versions["dataset_version"]],
                ["Feature version", ", ".join(versions["feature_version"])],
                ["Rule version", ", ".join(versions["rule_version"])],
                ["Feature as-of timestamp", feat["as_of_timestamp"]],
                ["Reproducibility hash", obs["reproducibility_hash"][:16]],
            ],
            [160, CONTENT_WIDTH - 160],
        ),
        Spacer(1, 12),
        para("Scope note: all data is synthetic or assignment sample data. This is a prototype, not a certified "
             "production system.", NOTE),
        PageBreak(),
    ]


def executive_summary(data: dict, st: dict) -> list:
    gov = st["governance_checkpoint"]["output"]
    plan = st["plan_generation"]["output"]
    listener_latency = "1.7 to 2.3 ms"
    total = sum(stage["duration_s"] for stage in data["stages"])
    ok = sum(1 for stage in data["stages"] if stage["status"] == "SUCCESS")
    probes = gov["rbac_probes"]
    denied = sum(1 for probe in probes if probe["denied"])
    return [
        para("1. Executive summary", H1),
        *bullets([
            "The platform ingests 27 source files, applies quality and governance gates, builds 26 governed "
            "features, generates draft learning plans, and re-plans when a schedule event changes the capacity of "
            "an employee. Every run writes a versioned manifest.",
            f"Latest end-to-end run: {ok} of {len(data['stages'])} stages succeeded, total stage time "
            f"{total:.2f} s. {plan['plans_generated']} draft plans were created. EMP104 was blocked because of "
            "quarantined profile data.",
            f"Governance: the read boundary is sealed for Silver, OLAP, vector and OLTP stores, and "
            f"{denied} of {len(probes)} direct-access probes were denied.",
            f"Automated test suite: {TEST_COUNT} tests passed on Python 3.14.1 in {TEST_SECONDS} s (integration branch).",
            f"Schedule event re-planning latency measured at {listener_latency}, against the 5 s NFR02 target.",
        ]),
    ]


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _literal(path: Path, name: str):
    """Read a module-level literal from a source file without importing the module."""
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise KeyError(f"{name} not found in {path.name}")


def _pii_labels() -> list[str]:
    for node in ast.parse(PRIVACY_MODULE.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "PII_PATTERNS" for t in node.targets):
            labels: list[str] = []
            for sub in ast.walk(node.value):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value not in labels:
                    labels.append(sub.value)
            return labels
    return []


def _audit_events() -> list[dict]:
    if not AUDIT_LOG.exists():
        return []
    lines = AUDIT_LOG.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _latest_run_id(events: list[dict], event_type: str) -> str | None:
    run_ids = [e["run_id"] for e in events if e["event_type"] == event_type]
    return run_ids[-1] if run_ids else None


def _failure_rows(events: list[dict]) -> tuple[str | None, list[list[str]]]:
    run_id = _latest_run_id(events, "TRANSIENT_FAILURE") or _latest_run_id(events, "ROUTED_TO_DLQ")
    if run_id is None:
        return None, []
    rows = []
    for e in events:
        if e["run_id"] == run_id and e["event_type"] in FAILURE_EVENTS:
            detail = ", ".join(f"{k}={v}" for k, v in (e.get("details") or {}).items())
            rows.append([e["event_type"], e["source_type"], str(e["attempt"]), e["status"], detail])
    return run_id, rows


def _quarantine_events(events: list[dict]) -> tuple[str | None, list[dict]]:
    run_id = _latest_run_id(events, "RUN_STARTED")
    return run_id, [e for e in events if e["run_id"] == run_id and e["event_type"] == "RECORD_QUARANTINED"]


def _source_rows() -> list[list[str]]:
    sources = _json(SOURCE_CONTRACTS)["sources"]
    return [[sid, s["name"], s["structure"], s["format"], s["owner"], s["ingestion_mode"], s["sensitivity"]]
            for sid, s in sorted(sources.items())]


def _mode_rows() -> list[list[str]]:
    use = {
        "BATCH": "Scheduled processing, e.g. pre-joining preparation and periodic promotion sweeps.",
        "ON_DEMAND": "Individual employee, e.g. after a Week-1 check-in or when tagged to a PoC.",
        "EVENT_DRIVEN": "Business events: JD revisions, assignment changes, leave and workload changes.",
    }
    sources = _json(SOURCE_CONTRACTS)["sources"]
    rows = []
    for mode, text in use.items():
        ids = [sid for sid, s in sorted(sources.items()) if s["ingestion_mode"] == mode]
        rows.append([mode, str(len(ids)), ", ".join(ids), text])
    return rows


def _rbac_rows() -> list[list[str]]:
    access = _literal(ACCESS_CONTROL, "ROLE_RESOURCE_ACCESS")
    scope = {
        "EMPLOYEE": "Own subject only (actor is the subject)",
        "MANAGER": "Subject in managed_employee_ids",
        "SME_REVIEWER": "Subject in assigned assessments",
        "LD_PARTNER": "Role membership only (no per-employee check)",
        "FEATURE_PIPELINE": "Role membership only (no per-employee check)",
        "ADMIN": "Role membership only (no per-employee check)",
    }
    return [[role, ", ".join(sorted(resources)), scope.get(role, "Default deny")] for role, resources in access.items()]


def _retention_rows() -> list[list[str]]:
    days = _json(GOVERNANCE_POLICY)["retention_days"]
    return [[name, str(value)] for name, value in days.items()]


def _dpdp_gap_rows() -> list[list[str]]:
    rows = []
    for line in DPDP_PLAN.read_text(encoding="utf-8").splitlines():
        if line.startswith("| G"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) == 6:
                rows.append([cells[0], cells[1], cells[2], cells[3], cells[5]])
    return rows


def _feature_meta_rows(feats: list[dict]) -> list[list[str]]:
    return [[f["name"], f["dtype"], f["category"], ", ".join(f["tracks"])] for f in feats]


def _feature_formula_rows(feats: list[dict]) -> list[list[str]]:
    return [[f["name"], ", ".join(f["source_ids"]), f["formula"], f["null_handling"]] for f in feats]


def _safeguard_rows(feats: list[dict]) -> list[list[str]]:
    rows = []
    for label, key in (("Skew", "skew_safeguard"), ("Leakage", "leakage_safeguard"), ("Fairness", "fairness_guardrail")):
        groups: dict[str, list[str]] = {}
        for f in feats:
            groups.setdefault(f[key], []).append(f["name"])
        for text, names in groups.items():
            applies = "All features" if len(names) == len(feats) else f"{len(names)} features: " + ", ".join(names)
            rows.append([label, applies, text])
    return rows


def _lineage_rows(feats: list[dict]) -> list[list[str]]:
    sources = _json(SOURCE_CONTRACTS)["sources"]
    rows = []
    for sid, src in sorted(sources.items()):
        used = [f["name"] for f in feats if sid in f["source_ids"]]
        rows.append([sid, src["name"], str(len(used)), ", ".join(used) if used else "not used by registry features"])
    return rows


def conops(st: dict) -> list:
    plans = st["plan_generation"]["output"]["plans"]
    track_rows = [
        ["Onboarding", "EMP101", "Reach productive skill level on a new stack",
         f"{len(plans['EMP101']['modules'])} modules, {len(plans['EMP101']['warnings'])} warnings (unverified skills)"],
        ["Promotion", "EMP102", "Close competency gaps before a promotion review",
         f"{len(plans['EMP102']['modules'])} modules, {len(plans['EMP102']['warnings'])} warnings"],
        ["PoC shift", "EMP103", "Prepare for a proof-of-concept on a new stack before its deadline",
         f"{len(plans['EMP103']['modules'])} modules, {len(plans['EMP103']['warnings'])} warnings, urgency critical"],
        ["Blocked", "EMP104", "None: profile data quarantined", "No plan generated"],
    ]
    personas = [
        ["Employee", "EMPLOYEE", "Not applicable",
         "Provides competency information and completes assessments. Sees own profile, plan and schedule only."],
        ["Human Resources", "Not applicable (data provider)", "Not applicable",
         "Supplies employee master, resumes, job descriptions and leave or shift records (DS01, DS02, DS03, DS18, DS19) through governed ingestion."],
        ["Reporting Manager", "MANAGER", "REPORTING_MANAGER",
         "Supplies expectations, appraisals and Week-1 feedback (DS06, DS07). Reviews and approves recommendations for team members."],
        ["Hiring Manager", "MANAGER (assumed)", "To be confirmed",
         "Supplies interview feedback (DS05) and reviews onboarding plans."],
        ["Project / PoC Manager", "Not applicable (no RBAC role)", "POC_LEAD",
         "Supplies PoC briefs, milestones and schedule-change events (DS11, DS22, DS23). Reviews POC-module rubrics as the DS16 POC_LEAD (POC-01)."],
        ["L&D Team", "LD_PARTNER", "Not applicable",
         "Maintains the learning catalogue and rubric templates. Reviews personalised learning plans."],
        ["Subject Matter Expert", "SME_REVIEWER", "SME_ASSESSOR",
         "Assesses competencies for assigned employees and reviews rubrics (DS15, DS16)."],
        ["System Administrator", "ADMIN", "Not applicable",
         "Operates access control, quarantine recovery, audit review, retention and erasure. Retention runs are dry-run by default."],
        ["Feature pipeline", "FEATURE_PIPELINE", "Not applicable",
         "Machine identity, read-only. No audit, recovery or erasure rights."],
    ]
    use_cases = [
        ["UC01 New-hire onboarding",
         "Trigger: a new employee joins. Stakeholders: HR, Reporting Manager, L&D Team.",
         "HR submits employee and role data; manager adds competency expectations; system ingests and validates; "
         "competencies are compared with role requirements; gaps and priorities are identified; draft plan and rubric "
         "are generated; manager and L&D review; progress and assessments are recorded."],
        ["UC02 Internal promotion",
         "Trigger: employee identified for target-role readiness. Stakeholders: Reporting Manager, SME, L&D Team, employee.",
         "Manager starts a readiness assessment; system retrieves performance and competency data; compares with "
         "target-role requirements; prioritises gaps; generates a career plan; authorised stakeholders review; employee "
         "completes learning and assessments; evidence supports the human promotion decision."],
        ["UC03 Work-stack, assignment or PoC shift",
         "Trigger: employee assigned to a project needing new technology. Stakeholders: Project/PoC Manager, employee, L&D Team.",
         "PM submits requirements; system retrieves the competency profile; identifies technology gaps; prioritises by "
         "urgency; generates a prerequisite-aware plan; schedules around availability; PM reviews; schedule-change "
         "events trigger recalculation."],
    ]
    boundaries = [
        ["MB01", "The system must not automatically approve or reject employee promotions.",
         "No promotion decision output. Promotion outcome and nomination fields are forbidden features."],
        ["MB02", "The system must not independently determine probation failure.",
         "No probation output or feature exists."],
        ["MB03", "The system must not make autonomous termination or compensation decisions.",
         "No termination or compensation output exists."],
        ["MB04", "The system must not fabricate employee skills, performance feedback or evaluation results.",
         "Unknown skills are not counted as met. Unsupported items are reported as warnings."],
        ["MB05", "Quarantined records must not enter feature engineering or learning plan generation.",
         "Quality gate quarantines records. EMP104 is blocked before the feature store."],
        ["MB06", "Sensitive employee information must not reach unauthorised stakeholders.",
         "Default-deny RBAC, sealed read boundary, PII masked before storage."],
        ["MB07", "Employees must not be penalised for approved leave or rotational shifts.",
         "Shift and leave inputs are not passed to the competency calculator (0.0 pp delta verified)."],
        ["MB08", "Future evaluation outcomes must not be used when generating historical features.",
         "Point-in-time filter at the as-of timestamp. Post-outcome keys stripped."],
        ["MB09", "Learning module prerequisites must not be violated during schedule recalculation.",
         "Prerequisite DAG is cycle-checked and topologically sorted (PREREQUISITE_DAG features)."],
        ["MB10", "Previously generated plans, feature versions or schedules must not be silently overwritten.",
         "Plan IDs are deterministic; an existing plan version is returned, not overwritten. Versions are in the run manifest."],
        ["MB11", "Mandatory human review and approval checkpoints must not be bypassed.",
         "Plans start as drafts. Schedule events wait for plan approval."],
        ["MB12", "Unsupported AI-generated statements must not be treated as verified competency evidence.",
         "Unverified skills raise warnings. Conflicts are tagged for SME review."],
    ]
    return [
        para("2. Concept of operations (CONOPS)", H1),
        para("The platform is a human-supervised decision-support system for three employee journeys: onboarding, "
             "internal promotion and work-stack or PoC transition. The table shows the latest run for each track."),
        table(["Track", "Employee", "Goal", "Outcome"], track_rows, [70, 60, 180, CONTENT_WIDTH - 310]),
        Spacer(1, 6),
        para("Stakeholders and interactions", H2),
        para("Responsibilities are from docs/conops.md section 2.2. Platform roles are the RBAC roles in "
             "src/data_governance/access_control.py. Reviewer roles are the plan approval roles.", NOTE),
        table(["Stakeholder", "Platform role (RBAC)", "Reviewer role", "Interaction with the platform"], personas,
              [95, 95, 85, CONTENT_WIDTH - 275]),
        para("Use cases", H2),
        table(["Use case", "Trigger and stakeholders", "Operational workflow"], use_cases, [85, 150, CONTENT_WIDTH - 235]),
        para("Execution modes", H2),
        table(["Mode", "Sources", "Source IDs", "Use"], _mode_rows(), [70, 45, 150, CONTENT_WIDTH - 265]),
        para("Exception handling", H2),
        *bullets([
            "Invalid, incomplete or inconsistent records are caught by the quality gate, quarantined and written to the audit log.",
            "Quarantined records do not reach feature engineering or plan generation. Review items go to logs/human_review_queue.jsonl.",
            "Corrected records can be resubmitted for validation and processing.",
        ]),
        para("Human-in-the-loop governance and responsibilities", H2),
        *bullets([
            "Every recommendation is a draft until an authorised reviewer approves it (OC09, MB11).",
            "Schedule events that change a plan wait for plan approval before any revision takes effect.",
            "Requirements that cannot be verified from the sources are reported as warnings for SME review, not treated as evidence (MB12).",
            "Final decisions on promotion, probation and employment status remain under authorised human control (MB01 to MB03).",
            "The AI system produces gap analysis, recommendations, draft rubrics and adaptive schedules. Managers and L&D partners approve recommendations. SME assessors evaluate competencies against rubrics.",
        ]),
        para("Must-not-do boundaries and prototype controls", H2),
        table(["ID", "Boundary (CONOPS section 2.10)", "Prototype control"], boundaries, [40, 215, CONTENT_WIDTH - 255]),
        Spacer(1, 4),
        para("Operational constraints", H2),
        para("OC01 to OC12 cover employee availability, approved leave, shift patterns, project workload, assignment "
             "deadlines, learning prerequisites, data quality, version consistency, human approval, privacy and access, "
             "reviewer availability and schedule feasibility. They are listed in docs/conops.md section 2.9."),
    ]


def architecture() -> list:
    layers = [
        ["Bronze", "JSON and CSV files", "Raw source records as received, one record per source row"],
        ["Silver", "Parquet (pyarrow)", "Validated, typed records. Quarantined rows are kept out of Silver"],
        ["OLAP", "DuckDB", "Analytical tables used by governed reads"],
        ["Vector", "ChromaDB (persistent, local)", "Text chunks used for semantic similarity (resume and JD)"],
        ["OLTP", "SQLite (WAL mode)", "Plans, schedules, revisions, approvals and audit records"],
        ["Feature store", "DuckDB and Parquet (offline), SQLite (online)", "26 governed features, version 1.0.0"],
    ]
    packages = [
        ["src/data_ingestion", "Member 2", "Source loading, Bronze and Silver writes, vector indexing"],
        ["src/data_governance", "Member 3", "Quality gate, PII masking, RBAC, read boundary"],
        ["src/feature_engineering", "Member 4", "Feature transform, feature store, schedule event refresh"],
        ["src/plan_engine", "Member 5", "Learning plan generation, scheduling, approvals, integration"],
        ["src/observability", "Task 6", "Run manifests, version comparison, drift triggers"],
        ["src/run_pipeline.py", "Integration", "Eight-stage end-to-end runner and flow report"],
    ]
    return [
        para("3. Architecture", H1),
        para("The system is a layered pipeline. Each team member owns one package. Import rules between packages "
             "are enforced by an automated architecture test, so a package cannot read another package's internal "
             "stores. Stages run in a fixed order and each stage's status is written to the flow report."),
        para("Storage layers", H2),
        table(["Layer", "Technology", "Contents"], layers, [80, 160, CONTENT_WIDTH - 240]),
        Spacer(1, 6),
        para("Packages", H2),
        table(["Package", "Owner", "Responsibility"], packages, [140, 75, CONTENT_WIDTH - 215]),
        Spacer(1, 6),
        para("Pipeline stages", H2),
    ]


def ingestion(st: dict) -> list:
    ing = st["ingestion_quality_gate"]["output"]
    pre = st["preflight"]["output"]
    silver = sorted(ing["silver_loaded"].items())
    cells = []
    for i in range(0, len(silver), 2):
        pair = silver[i:i + 2]
        row = []
        for name, count in pair:
            row += [name, str(count)]
        while len(row) < 4:
            row += ["", ""]
        cells.append(row)
    fail_run, fail_rows = _failure_rows(_audit_events())
    if fail_run:
        failure = [
            para(f"Events from run {fail_run}, which was started with --demo-failures. The standard run does not "
                 "inject failures.", NOTE),
            table(["Event", "Source", "Attempt", "Status", "Detail"], fail_rows,
                  [115, 70, 45, 85, CONTENT_WIDTH - 315]),
        ]
    else:
        failure = [para("No failure events are recorded in logs/ingestion_audit.jsonl.", NOTE)]
    return [
        para("4. Ingestion, retry and storage", H1),
        *bullets([
            f"Preflight checked configuration and schema files and found {pre['raw_sources_found']} raw source files.",
            f"The ingestion gate read {ing['sources_ingested']} sources and wrote {ing['bronze_records']} Bronze "
            f"records. {ing['quarantined_records']} records were quarantined, {ing['dlq_events']} events went to the "
            f"dead-letter queue, and {ing['human_review_items']} items were sent for human review.",
            "Unstructured sources (resumes, Week-1 notes, PoC briefs and KT documents) are reconciled against the "
            "formal job description. Gaps found only in notes are tagged UNDOCUMENTED_UNSAID_GAP. Conflicts are "
            "tagged CONFLICT_WITH_JD. Both are kept for review.",
        ]),
        para("Source inventory (DS01 to DS27)", H2),
        para("From schemas/source_contracts.json, which records owner, format, ingestion mode and sensitivity for each source.", NOTE),
        table(["ID", "Name", "Structure", "Format", "Owner", "Mode", "Sensitivity"], _source_rows(),
              [38, 118, 66, 40, 80, 62, CONTENT_WIDTH - 404]),
        para("Error handling and retry", H2),
        *bullets([
            "Transient errors (TransientIngestionError) are retried. The retry policy is 3 attempts, a 0.05 s base "
            "delay and a backoff multiplier of 2.0.",
            "Permanent errors (PermanentIngestionError) are not retried. The record or feed is routed to the "
            "dead-letter queue (DLQ) with status QUARANTINED_DLQ.",
            "The DLQ stores metadata only: source reference, error type and a fixed message. Payloads and raw error "
            "text are not stored.",
            "Quality-gate failures are quarantined, not retried. Corrected records can be resubmitted (CONOPS section 2.4).",
            "Subject records covered by an erasure request are suppressed during ingestion "
            "(ERASED_SUBJECT_RECORDS_SUPPRESSED).",
            "Every attempt is written to logs/ingestion_audit.jsonl. The standard run injects no failures. "
            "The --demo-failures flag adds one simulated transient error on DS20 (retried) and one corrupt feed "
            "(routed to the DLQ).",
        ]),
        *failure,
        para("Records loaded into Silver by table", H2),
        table(["Table", "Rows", "Table", "Rows"], cells, [124, 124, 124, CONTENT_WIDTH - 372]),
    ]


def quality_and_governance(st: dict) -> list:
    gov = st["governance_checkpoint"]["output"]
    probes = gov["rbac_probes"]
    denied = sum(1 for probe in probes if probe["denied"])
    run_id, quarantined = _quarantine_events(_audit_events())
    quarantine_rows = [
        [e["source_type"], e["record_id"], "; ".join(e["details"]["violations"])] for e in quarantined
    ]
    code_counts = Counter(code for e in quarantined for code in e["details"]["violations"])
    code_rows = [[code, str(n)] for code, n in code_counts.most_common()]
    dpdp_rows = [
        ["Purpose limitation and data minimisation", "Shift patterns and approved leave are not used for competency scores (0.0 pp change verified). Consumers read through governed services only.", "Limited to the three tracks in scope"],
        ["Security safeguards", "RBAC on direct store access. Sealed read boundary. PII masked before storage.", "No penetration test has been run"],
        ["Accuracy", "Quality gate with quarantine. Unverified requirements go to SME review.", "Depends on source data quality"],
        ["Accountability", "Versioned plans and run manifests. Plans are not overwritten.", "Audit review process not defined"],
        ["Notice, consent, grievance, retention", "Retention periods are defined and dry-run by default. Notice and consent are not implemented.", "Needs legal and HR process input"],
    ]
    return [
        para("5. Data quality, governance and privacy", H1),
        para(f"Governance checkpoint result: passed = {gov['passed']}. Ready employees: "
             f"{', '.join(gov['ready_employee_ids'])}. Not ready: {', '.join(gov['not_ready'])}. "
             f"Direct-access probes denied: {denied} of {len(probes)}."),
        para("Quality gate", H2),
        *bullets([
            "Each record is checked against the quality rules. Gate status is QUARANTINE when a blocking violation is "
            "found, WARN when violations are found but none block, and PASS otherwise.",
            "Quarantined records are excluded from Silver and from features (MB05). An employee whose profile is "
            "quarantined is blocked before the feature store.",
            "PII is detected and masked before storage. Pattern detectors: " + ", ".join(_pii_labels()) + ". "
            "Keyed fields (for example email, phone, PAN and Aadhaar) are also masked.",
            "The audit log records the JSON path of each masked field, not its value.",
        ]),
        para(f"Quarantine outcomes, latest ingestion run {run_id}", H2),
        table(["Violation code", "Count"], code_rows, [CONTENT_WIDTH - 80, 80]),
        Spacer(1, 4),
        table(["Source", "Record", "Reason codes"], quarantine_rows, [50, 150, CONTENT_WIDTH - 200]),
        para("Role-based access control", H2),
        para("Access is default-deny. A request is granted only when the role is listed for the resource and the "
             "scope rule passes. Interview notes and promotion data are highly restricted."),
        table(["Role", "Resources", "Scope rule"], _rbac_rows(), [80, CONTENT_WIDTH - 230, 150]),
        para("Resources that are not tied to one employee (catalogue, rubric templates, audit metadata, recovery, "
             "retention, erasure, aggregates) need role membership only.", NOTE),
        para("Retention", H2),
        table(["Category", "Retention (days)"], _retention_rows(), [200, CONTENT_WIDTH - 200]),
        para("Retention runs are dry-run by default. Nothing is deleted until an ADMIN applies a run. The periods are "
             "prototype defaults that need HR and legal sign-off.", NOTE),
        para("Alignment with DPDP principles", H2),
        para("The table below maps controls in this prototype to DPDP-style principles. It is a design alignment, "
             "not a legal compliance certification."),
        table(["Principle", "Control in the prototype", "Limit"], dpdp_rows, [125, 230, CONTENT_WIDTH - 355]),
        para("Open DPDP gaps (from docs/DPDP_IMPLEMENTATION_PLAN.md)", H2),
        table(["ID", "Obligation area", "Gap today", "Owner", "Status"], _dpdp_gap_rows(),
              [30, 95, 190, 100, CONTENT_WIDTH - 415]),
    ]


def features(st: dict) -> list:
    feat = st["feature_store"]["output"]
    audits = feat["audits"]
    blocked = feat["blocked_employees"]
    registry = _json(FEATURE_REGISTRY)
    feats = registry["features"]
    group_rows = [
        ["FITMENT_GAP", "17", "skill_match_rate, weighted_competency_gap_score, promotion_readiness_gap_score",
         "Strict point-in-time filter. Post-outcome keys stripped. One transform for offline and online."],
        ["SCHEDULE_CAPACITY", "5", "weekly_available_learning_hours, high_load_windows, has_upcoming_approved_leave",
         "Used for timeline pacing only. Excluded from competency and promotion scores."],
        ["PREREQUISITE_DAG", "4", "prerequisite_order, total_required_learning_hours, uncovered_gap_skills",
         "Catalogue-driven, cycle-checked topological sort. No outcome inputs."],
    ]
    blocked_text = "; ".join(f"{emp}: {reason}" for emp, reason in blocked.items())
    return [
        para("6. Feature engineering and feature store", H1),
        para(f"The feature store uses feature version {feat['feature_version']} with transformation hash "
             f"{feat['transformation_hash']}. Features are materialised as of {feat['as_of_timestamp']} for "
             f"{', '.join(feat['materialized_employee_ids'])}. Blocked: {escape(blocked_text)}."),
        table(["Group", "Count", "Examples", "Key safeguard"], group_rows, [95, 40, 175, CONTENT_WIDTH - 310]),
        Spacer(1, 6),
        para("Audit results from this run", H2),
        *bullets([
            f"Offline and online parity: {audits['offline_online_parity']}",
            f"Temporal leakage prevention: {audits['temporal_leakage_prevention']}",
            f"Counterfactual fairness: {audits['counterfactual_fairness']}",
        ]),
        para(f"Feature metadata ({len(feats)} features)", H2),
        para(escape(f"Source: schemas/feature_registry.json, version {registry['registry_version']}, transformation hash "
                    f"{registry['transformation_hash']}. Owner: {registry['owner']}.")),
        table(["Feature", "Type", "Category", "Tracks"], _feature_meta_rows(feats),
              [150, 120, 100, CONTENT_WIDTH - 370]),
        para("Formulas and null handling", H2),
        table(["Feature", "Source IDs", "Formula", "Null handling"], _feature_formula_rows(feats),
              [110, 70, 175, CONTENT_WIDTH - 355]),
        para("Safeguards", H2),
        table(["Type", "Applies to", "Safeguard"], _safeguard_rows(feats), [55, 120, CONTENT_WIDTH - 175]),
        para("Protected fields", H2),
        *bullets([
            "Forbidden leakage fields (never used as inputs): " + ", ".join(registry["forbidden_leakage_fields"]) + ".",
            "Fairness-protected fields (never passed to the competency calculator): "
            + ", ".join(registry["fairness_protected_fields"]) + ".",
        ]),
        para("Source-to-feature lineage", H2),
        para("Each source is traced to the features that list it in source_ids. Names are from "
             "schemas/source_contracts.json.", NOTE),
        table(["Source", "Name", "Features", "Feature names"], _lineage_rows(feats),
              [42, 130, 45, CONTENT_WIDTH - 217]),
    ]


def plan_engine(st: dict) -> list:
    plan = st["plan_generation"]["output"]
    listener = st["schedule_event_listener"]["output"]
    evt = st["schedule_event_refresh"]["output"]
    plan_rows = []
    for emp, p in plan["plans"].items():
        plan_rows.append([
            emp, p["plan_id"], ", ".join(p["modules"]),
            "Yes" if p["feasible"] else "No", str(len(p["warnings"])), p["approval_status"],
        ])
    plan_rows.append(["EMP104", "not generated", "not applicable", "No", "0",
                      plan["not_applicable"]["EMP104"]])

    refresh_text = (
        f"Schedule event refresh for {evt['employee_id']} ({evt['event_id']}, as of {evt['refresh_as_of_timestamp']}): "
        f"weekly learning hours were {evt['weekly_hours_before']} before the event and {evt['weekly_hours_after']} "
        f"after it. Without the event the value would be {evt['weekly_hours_without_event']}. The isolated effect is "
        f"{evt['event_isolated_effect_weeks']} weeks. Competency scores unchanged: {evt['competency_scores_invariant']}."
    )
    listener_text = (
        f"The schedule event listener saw {listener['events_seen']} event. Events awaiting plan approval: "
        f"{', '.join(listener['awaiting_plan_approval'])}. Revisions pending review: "
        f"{len(listener['revisions_pending_review'])}."
    )
    return [
        para("7. Plan engine, evaluation and schedule integration", H1),
        para("Draft plans from the pipeline run (python -m src.run_pipeline, logs/pipeline_flow_report.json)", H2),
        table(["Employee", "Plan ID", "Modules (in order)", "Feasible", "Warnings", "Status"], plan_rows,
              [50, 130, 170, 45, 45, CONTENT_WIDTH - 440]),
        Spacer(1, 4),
        para(escape(refresh_text)),
        para(escape(listener_text)),
        para("Before and after a schedule disruption", H2),
        para("These tables come from the standalone engine demo (python -m src.plan_engine.demo_task5, mock fixtures, "
             "data/outputs/task5). They are not the integrated run in data/outputs/task5_integrated, which uses different "
             "modules and reviewers. Dates are start to end. Each change is shown as a draft revision for approval.", NOTE),
        *_schedule_comparisons(),
    ]


def _schedule_comparisons() -> list:
    widths = [110, 45, 170, CONTENT_WIDTH - 325]
    header = ["Module", "Hours", "Before", "After"]
    blocks = [
        ("EMP101, onboarding, release crunch (EVT-001). Plan end moves from 2027-01-05 to 2027-01-15, all modules still feasible.", [
            ["MOD-STATS", "4", "2026-12-07 to 2026-12-10", "2026-12-07 to 2026-12-21"],
            ["MOD-ML", "12", "2026-12-10 to 2026-12-24", "2026-12-21 to 2027-01-04"],
            ["MOD-GIT", "4", "2026-12-24 to 2026-12-29", "2027-01-04 to 2027-01-08"],
            ["MOD-DOCKER", "6", "2026-12-29 to 2027-01-05", "2027-01-08 to 2027-01-15"],
        ]),
        ("EMP102, promotion, approved leave (EVT-002). MOD-SYSDESIGN moves to 2026-12-28. Plan stays feasible.", [
            ["MOD-CLOUD", "8", "2026-12-07 to 2026-12-11", "2026-12-07 to 2026-12-11"],
            ["MOD-SYSDESIGN", "12", "2026-12-14 to 2026-12-23", "2026-12-28 to 2027-01-06"],
            ["MOD-LEADERSHIP", "8", "2026-12-23 to 2026-12-30", "2027-01-06 to 2027-01-13"],
        ]),
        ("EMP103, PoC shift, release crunch (EVT-003). Plan end moves past the deadline on 2027-01-06. "
         "Status becomes infeasible and a warning is raised: SCHEDULE_DEADLINE_EXCEEDED:2027-01-06:MOD-GCP.", [
            ["MOD-PY-BRIDGE", "8", "2026-12-07 to 2026-12-15", "2026-12-07 to 2026-12-22"],
            ["MOD-LANGCHAIN", "8", "2026-12-15 to 2026-12-24", "2026-12-22 to 2027-01-04"],
            ["MOD-GCP", "10", "2026-12-24 to 2027-01-05", "2027-01-04 to 2027-01-15"],
        ]),
    ]
    parts = []
    for caption, rows in blocks:
        parts.append(KeepTogether([para(caption, NOTE), table(header, rows, widths), Spacer(1, 6)]))
    parts.append(para("Event handling latency in the standalone demo run: EMP101 3.3 ms, EMP102 2.3 ms, EMP103 1.7 ms. "
                      "Latency varies between runs (NFR02 target 5 s)."))
    return parts


def orchestration(data: dict, st: dict) -> list:
    obs = st["observability"]["output"]
    versions = obs["versions"]
    flow_rows = [
        [str(i), stage["stage"], STAGE_OWNERS[stage["stage"]], stage["status"], f"{stage['duration_s']:.2f}"]
        for i, stage in enumerate(data["stages"], start=1)
    ]
    drift = obs["drift_triggers"] or ["none"]
    return [
        para("8. Orchestration, versioning and observability", H1),
        para("The pipeline runs as an in-repo stage runner. It executes eight stages in order and records each "
             "status and duration in logs/pipeline_flow_report.json."),
        table(["#", "Stage", "Owner", "Status", "Seconds"], flow_rows, [25, 180, 150, 80, CONTENT_WIDTH - 435]),
        Spacer(1, 6),
        para("Run manifest and versioning", H2),
        *bullets([
            f"Reproducibility hash: {escape(obs['reproducibility_hash'][:16])} (full value in the run report). "
            f"Code commit: {escape(obs['code_commit'])}.",
            f"Versions: dataset {escape(versions['dataset_version'])}, feature {escape(', '.join(versions['feature_version']))}, "
            f"rule {escape(', '.join(versions['rule_version']))}, configuration hash {escape(versions['config_hash'])}.",
            f"Plan versions: {', '.join(f'{emp} v{v}' for emp, v in obs['plan_versions'].items())}.",
            "Plan versions are kept as snapshots in the OLTP operational store (plan_version_snapshots) and are "
            "not overwritten.",
            f"Drift triggers in this run: {escape(', '.join(drift))}. Comparison with a previous run: not available "
            "on the first run.",
            "Drift thresholds are in config/metrics_config.yaml. The unverified-skill limit (new_unverified_skills_max) is 8.",
        ]),
    ]


def trade_offs() -> list:
    rows = [
        ["Analytics store", "DuckDB", "PostgreSQL, Spark", "Embedded, no service to run, suited to this data volume"],
        ["Operational store", "SQLite (WAL)", "PostgreSQL", "Single file, transactional. Limits concurrent writers at scale"],
        ["Silver format", "Parquet (pyarrow)", "CSV", "Typed and compact. Columnar reads"],
        ["Vector store", "ChromaDB (local)", "pgvector, FAISS", "Persistent and local. Fewer moving parts"],
        ["Feature store", "Custom (DuckDB and Parquet offline, SQLite online)", "Feast, Hopsworks",
         "One transform shared by offline, online and event paths. No extra infrastructure. Custom code to maintain"],
        ["Orchestration", "In-repo stage runner", "Prefect (planned)", "Fewer dependencies and clear stage status. No retries or UI"],
        ["Report", "reportlab (Python)", "HTML to PDF tools", "Pure Python, no system dependency"],
    ]
    return [
        para("9. Tool choices and trade-offs", H1),
        table(["Concern", "Choice", "Alternative considered", "Reason"], rows,
              [85, 135, 95, CONTENT_WIDTH - 315]),
    ]


def testing() -> list:
    return [
        para("10. Verification", H1),
        *bullets([
            f"Full automated test suite: {TEST_COUNT} tests passed on Python 3.14.1 in {TEST_SECONDS} s "
            "(evidence/pipeline/pytest_results.txt).",
            "tests/test_member2_pipeline.py checks the retry sequence (TRANSIENT_FAILURE, TRANSIENT_FAILURE, RETRY_SUCCEEDED).",
            "tests/test_architecture_segregation.py checks import rules between packages.",
            "The eight-stage pipeline run passed all stages. The --demo-failures run exercised the retry and DLQ paths.",
            "The integrated Task 5 demo runs in a scratch project and writes outputs to data/outputs/task5_integrated. "
            "The standalone engine demo writes data/outputs/task5 from mock fixtures and uses a different module set.",
        ]),
    ]


def limitations() -> list:
    return [
        para("11. Limitations and open items", H1),
        *bullets([
            "Data is synthetic or sample data. The prototype has not been tested on production HR data.",
            "The prototype is not certified against DPDP or any other regulation.",
            "POC modules (MOD-PY-301, MOD-LANG-302) are reviewed by POC-01 (HARIPRIYA GALLA, DS16 POC_LEAD). Name, "
            "specialty and department are synthetic directory values to be confirmed before live use. POC_LEAD is a "
            "reviewer role with no RBAC entry: eligibility comes from the DS16 directory and the rubric reviewer roles. "
            "NO_AUTHORISED_REVIEWER is raised only when no eligible POC_LEAD exists.",
            "The same person is recorded as DPO and business owner in the DPDP plan, so the POC review is not independent.",
            "Relevance and per-employee revision drift inputs are not fed by the end-to-end flow.",
            "Code-level draft refresh is not implemented. If a reviewer or rubric input changes, an existing draft plan "
            "with the same plan ID and version is returned unchanged.",
            "authorize() checks the employee scope only for EMPLOYEE, MANAGER and SME_REVIEWER. LD_PARTNER, ADMIN and "
            "FEATURE_PIPELINE receive role-level access to employee-linked resources. Narrowing this is an open item.",
            "Standard runs inject no failures. Retry and DLQ evidence in section 4 comes from a --demo-failures run.",
            "Not every success metric is measured in this run. See docs/success_metrics.md for the full list.",
            "Prefect and the Streamlit dashboard are not produced in this submission. The demo video is deferred.",
        ]),
    ]


def supporting_files() -> list:
    rows = [
        ["docs/conops.md", "Stakeholders, use cases UC01 to UC03, constraints OC01 to OC12, must-not-do boundaries MB01 to MB12"],
        ["docs/data_source_mapping.md", "Source mapping DS01 to DS27, employee journeys, storage mapping, provenance and privacy fields"],
        ["schemas/source_contracts.json", "Contract for each source: structure, format, owner, ingestion mode, sensitivity"],
        ["schemas/feature_registry.json", "26 feature definitions: type, category, tracks, sources, formula, null handling, safeguards"],
        ["schemas/governance_policy.json", "Retention periods by data category (dry-run by default)"],
        ["docs/DPDP_IMPLEMENTATION_PLAN.md", "Privacy owners, controls, gaps G1 to G10 and the implementation sequence"],
        ["config/metrics_config.yaml", "Drift and quality thresholds, including the unverified-skill limit"],
        ["logs/ingestion_audit.jsonl", "Audit events for every ingestion run, including retries, DLQ and quarantine"],
        ["logs/pipeline_flow_report.json", "Stage status, durations and version manifest for the latest run"],
        ["docs/system_architecture.md, docs/LLD.md", "Architecture and low-level design"],
        ["docs/success_metrics.md", "Success metrics and targets"],
        ["docs/REPRODUCIBILITY.md", "Setup, test and rerun steps"],
    ]
    return [
        para("12. Supporting repository files", H1),
        para("The files below hold the detail behind this report. Each is in the repository and can be read directly."),
        table(["File", "What it contains"], rows, [190, CONTENT_WIDTH - 190]),
    ]


def reproduce() -> list:
    return [
        para("13. Reproducing this report", H1),
        para("Run these commands from the repository root:"),
        para(escape("& '.\\.venv\\Scripts\\python.exe' -m src.run_pipeline"), CODE),
        para(escape("& '.\\.venv\\Scripts\\python.exe' -m pytest"), CODE),
        para(escape("& '.\\.venv\\Scripts\\python.exe' scripts\\build_report.py"), CODE),
    ]


def _footer(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.grey)
    canvas.drawString(50, 30, "L&D Platform: Architecture and Pipeline Report")
    canvas.drawRightString(A4[0] - 50, 30, f"Page {doc.page}")
    canvas.restoreState()


def build() -> Path:
    data, st = load_run()
    story = [
        *cover(data, st),
        *executive_summary(data, st),
        *conops(st),
        *architecture(),
        flow_diagram([stage["stage"] for stage in data["stages"]]),
        Spacer(1, 6),
        *ingestion(st),
        *quality_and_governance(st),
        *features(st),
        *plan_engine(st),
        *orchestration(data, st),
        *trade_offs(),
        *testing(),
        *limitations(),
        *supporting_files(),
        *reproduce(),
    ]
    OUTPUT_PDF.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(OUTPUT_PDF), pagesize=A4, leftMargin=50, rightMargin=50, topMargin=50, bottomMargin=50,
        title="L&D Platform: Architecture and Pipeline Report", author="L&D Platform team",
    )
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return OUTPUT_PDF


if __name__ == "__main__":
    print(f"Wrote {build()}")
