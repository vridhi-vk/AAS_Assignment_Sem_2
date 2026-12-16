"""
Governed READ path for engineered features (the way Member 5, a UI or an API should consume the feature store).

The feature store holds values derived from HR-restricted inputs (interview notes, appraisals). Reading it directly
would side-step Member 3's RBAC, so consumers go through ``GovernedFeatureAccess``:

  * the caller must be allowed to read the employee's learning plan (``SecureDataAccessService.authorize_derived_read``,
    audited like every other read), and
  * fields computed from inputs the caller may not see (e.g. ``promotion_readiness_gap_score`` from appraisals) are
    returned as ``None`` and listed in ``readiness_flags`` as ``WITHHELD_FOR_ROLE:<field>``.

Like Member 3's read boundary this is an in-process control: it does not stop a process that opens the DuckDB /
SQLite files directly (production needs database / OS permissions).
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Optional, Union

from src.data_governance.secure_access import Identity, SecureDataAccessService

from .common import FEATURE_VERSION
from .models import FeatureRecord
from .store import UnifiedFeatureStore


class GovernedFeatureAccess:
    """
    Read features as a named caller. The method names deliberately differ from the raw store's
    (``get_online_features`` / ``get_offline_features``): code outside Member 4 that calls those names is reading the
    store directly, and ``tests/test_member4_governed_reads.py`` fails on it.
    """

    def __init__(self, access: SecureDataAccessService, store: UnifiedFeatureStore) -> None:
        if access is None:
            raise ValueError("GovernedFeatureAccess requires a SecureDataAccessService.")
        self.access = access
        self._store = store

    @classmethod
    def for_project(cls, access: SecureDataAccessService, project_root: Union[str, Path]) -> "GovernedFeatureAccess":
        """Open the project's feature store (``storage/feature_store``) behind the governed read path."""
        return cls(access, UnifiedFeatureStore(Path(project_root) / "storage" / "feature_store"))

    def _minimise(self, record: Optional[FeatureRecord], withheld: list[str]) -> Optional[FeatureRecord]:
        if record is None or not withheld:
            return record
        return replace(
            record,
            **{name: None for name in withheld},
            readiness_flags=list(record.readiness_flags) + [f"WITHHELD_FOR_ROLE:{name}" for name in withheld],
        )

    def get_features(
        self, identity: Optional[Identity], employee_id: str, feature_version: str = FEATURE_VERSION
    ) -> Optional[FeatureRecord]:
        """Latest served feature vector (online store) for the employee, or None if none is materialised."""
        withheld = self.access.authorize_derived_read(identity, employee_id)   # raises AccessDenied (audited)
        return self._minimise(self._store.get_online_features(employee_id, feature_version), withheld)

    def get_features_as_of(
        self,
        identity: Optional[Identity],
        employee_id: str,
        as_of: Union[str, datetime],
        feature_version: str = FEATURE_VERSION,
        dataset_version: Optional[str] = None,
    ) -> Optional[FeatureRecord]:
        """Point-in-time feature snapshot (offline store): the current snapshot with as_of_timestamp <= ``as_of``."""
        withheld = self.access.authorize_derived_read(identity, employee_id)
        record = self._store.get_offline_features(employee_id, as_of, feature_version, dataset_version=dataset_version)
        return self._minimise(record, withheld)
