"""Task 6: versioning / reproducibility manifests and drift monitoring.

Pure functions over plain dictionaries: this package imports no other member package, so it can be tested alone.
The flow runner (``src/run_pipeline.py``) wires it in as the final stage.
"""

from src.observability.drift import DriftThresholds, evaluate_drift
from src.observability.versioning import (
    MANIFEST_RELATIVE_PATH,
    append_manifest,
    build_manifest,
    compare_manifests,
    load_manifests,
)

__all__ = [
    "DriftThresholds", "evaluate_drift", "MANIFEST_RELATIVE_PATH", "append_manifest",
    "build_manifest", "compare_manifests", "load_manifests",
]
