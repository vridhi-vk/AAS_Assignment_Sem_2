"""Run manifests: what produced each plan, so a run can be reproduced, compared and rolled back.

A manifest pins the dataset, feature, rule and config versions plus the code commit and the plan versions that came
out of a run. Two runs over the same inputs must give the same ``reproducibility_hash``; only run ids, timestamps
and latencies differ. Rollback itself is Member 2's audited ``restore_plan_version`` (a new version that re-activates
older approved content); the manifest records which plan versions exist so the right one can be chosen.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

MANIFEST_RELATIVE_PATH = Path("storage") / "observability" / "run_manifests.jsonl"
CONFIG_FILES = ("config/metrics_config.yaml", "schemas/governance_policy.json")
# Fields that define a result. Everything else in a plan row (latency, "created") legitimately varies.
_PLAN_IDENTITY_FIELDS = (
    "plan_id", "schedule_version", "feature_id", "feature_version", "rule_version", "lineage_id", "modules",
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def config_hash(project_root: Path, files: Sequence[str] = CONFIG_FILES) -> str:
    digest = hashlib.sha256()
    for name in files:
        path = Path(project_root) / name
        digest.update(name.encode("utf-8"))
        digest.update(path.read_bytes() if path.exists() else b"<missing>")
    return digest.hexdigest()[:16]


def code_commit(project_root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else "unknown"


def build_manifest(
    *,
    project_root: Path,
    flow_run_id: str,
    dataset_version: str,
    as_of: str,
    plans: Mapping[str, Mapping[str, Any]],
    not_applicable: Mapping[str, str],
    stage_statuses: Mapping[str, str],
    feature_snapshot_hash: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a JSON-safe manifest. ``plans`` is the ``plan_generation`` stage output keyed by employee."""
    identity = {
        emp: {k: row.get(k) for k in _PLAN_IDENTITY_FIELDS} for emp, row in sorted(plans.items())
    }
    versions = {
        "dataset_version": dataset_version,
        "feature_version": sorted({str(r.get("feature_version")) for r in plans.values()}),
        "rule_version": sorted({str(r.get("rule_version")) for r in plans.values()}),
        "config_hash": config_hash(project_root),
    }
    reproducible = {
        "as_of": as_of,
        "versions": versions,
        "plans": identity,
        "not_applicable": dict(sorted(not_applicable.items())),
        "feature_snapshot_hash": feature_snapshot_hash,
    }
    return {
        "flow_run_id": flow_run_id,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "code_commit": code_commit(project_root),
        "stage_statuses": dict(stage_statuses),
        **reproducible,
        "reproducibility_hash": _sha256(json.dumps(reproducible, sort_keys=True, default=str)),
    }


def append_manifest(project_root: Path, manifest: Mapping[str, Any]) -> Path:
    path = Path(project_root) / MANIFEST_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(manifest, sort_keys=True) + "\n")
    return path


def load_manifests(project_root: Path) -> List[Dict[str, Any]]:
    path = Path(project_root) / MANIFEST_RELATIVE_PATH
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def compare_manifests(previous: Mapping[str, Any], current: Mapping[str, Any]) -> Dict[str, Any]:
    """Explain a difference between two runs: which version keys moved and which employees' plans changed."""
    changed_versions = {
        key: {"previous": previous["versions"].get(key), "current": current["versions"].get(key)}
        for key in current["versions"]
        if previous["versions"].get(key) != current["versions"].get(key)
    }
    changed_plans = sorted(
        emp for emp in set(previous["plans"]) | set(current["plans"])
        if previous["plans"].get(emp) != current["plans"].get(emp)
    )
    return {
        "reproducible": previous["reproducibility_hash"] == current["reproducibility_hash"],
        "changed_versions": changed_versions,
        "changed_plans": changed_plans,
    }
