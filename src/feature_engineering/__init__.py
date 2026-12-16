"""
Section 4 - Feature Engineering & Unified Feature Store (Member 4).

Public surface (LLD Section 11):
    generate_features(clean, request) -> FeatureRecord
    save_features(record, store=...)  -> feature_id
    get_features(employee_id, as_of, feature_version, ...) -> FeatureRecord

Layout (dependencies point downward only):
    common.py          constants, exceptions, deterministic parsing/embedding helpers
    models.py          PipelineRequest / FeatureRecord (LLD Section 08 contract)
    leakage_guard.py   point-in-time + post-outcome guard
    transformer.py     ONE shared transform used by offline batch AND online serving
    registry.py        feature metadata registry (names, sources, formulas, safeguards)
    store.py           offline (DuckDB + Parquet) and online (SQLite WAL) stores
    reader.py          governed reads: SecureDataAccessService only, readiness enforced
    access.py          governed READS OF FEATURES for consumers (Member 5 / UI): RBAC + field minimisation
    service.py         batch / online / event-driven refresh + skew, leakage, fairness audits
    api.py             LLD Section 11 facade
    artifacts.py       exports registry JSON, store DDL and docs
    demo.py            CLI: --demo / --self-test / --export-artifacts   (python -m src.feature_engineering)
"""
from .access import GovernedFeatureAccess
from .api import generate_features, get_features, save_features
from .common import (
    FEATURE_VERSION,
    FeatureEngineeringError,
    FairnessViolationError,
    LeakageViolationError,
    PointInTimeUnavailableError,
    PrerequisiteCycleError,
    SkewParityError,
)
from .models import FeatureRecord, PipelineRequest
from .reader import GovernedFeatureDataReader
from .registry import FeatureMetadataRegistry
from .service import Member4FeatureService
from .store import UnifiedFeatureStore
from .transformer import UnifiedFeatureTransformer
from .leakage_guard import PointInTimeLeakageGuard

__all__ = [
    "FEATURE_VERSION", "FeatureEngineeringError", "FairnessViolationError", "LeakageViolationError",
    "PointInTimeUnavailableError", "GovernedFeatureAccess",
    "PrerequisiteCycleError", "SkewParityError", "FeatureRecord", "PipelineRequest",
    "GovernedFeatureDataReader", "FeatureMetadataRegistry", "Member4FeatureService", "UnifiedFeatureStore",
    "UnifiedFeatureTransformer", "PointInTimeLeakageGuard", "generate_features", "get_features", "save_features",
]
