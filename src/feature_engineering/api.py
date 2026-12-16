from __future__ import annotations

from .common import REPO_ROOT, FEATURE_VERSION
from .models import FeatureRecord, PipelineRequest
from .store import UnifiedFeatureStore
from .transformer import UnifiedFeatureTransformer

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional, Union





# =============================================================================
# 10. PUBLIC LLD SECTION 11 INTERFACES (M1 ORCHESTRATION & M5 INTEGRATION)
# =============================================================================

_DEFAULT_TRANSFORMER = UnifiedFeatureTransformer(feature_version=FEATURE_VERSION)


def generate_features(
    clean: Mapping[str, Any],
    request: PipelineRequest,
    *,
    execution_mode: str = "online_serving",
) -> FeatureRecord:
    """LLD Section 11 public signature: generate_features(clean, request) -> FeatureRecord."""
    return _DEFAULT_TRANSFORMER.transform(clean, request, execution_mode=execution_mode)


def save_features(
    record: FeatureRecord,
    store: Optional[UnifiedFeatureStore] = None,
    *,
    project_root: Path = REPO_ROOT,
) -> str:
    """LLD Section 11 public signature: save_features(record) -> str (feature_id)."""
    target_store = store or UnifiedFeatureStore(project_root / "storage" / "feature_store")
    return target_store.save_unified(record)


def get_features(
    employee_id: str,
    as_of: Union[datetime, str],
    feature_version: str = FEATURE_VERSION,
    *,
    store: Optional[UnifiedFeatureStore] = None,
    project_root: Path = REPO_ROOT,
    mode: str = "offline",
) -> Optional[FeatureRecord]:
    """
    LLD Section 11 public signature:
    get_features(employee_id, as_of, feature_version) -> FeatureRecord | None.
    Supports both `mode="offline"` (PIT historical lookup) and `mode="online"` (low-latency serving).

    Machine-to-machine helper with no caller identity. Anything that serves features to a person or to Member 5's
    plan engine must use ``GovernedFeatureAccess`` (RBAC + field minimisation) instead.
    """
    target_store = store or UnifiedFeatureStore(project_root / "storage" / "feature_store")
    if mode == "online":
        return target_store.get_online_features(employee_id, feature_version=feature_version)
    return target_store.get_offline_features(employee_id, as_of=as_of, feature_version=feature_version)


