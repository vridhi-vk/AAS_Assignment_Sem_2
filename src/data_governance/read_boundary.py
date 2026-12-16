"""
Read boundary: makes direct reads of the data stores fail unless they come through a trusted path.

``SecureDataAccessService`` is the sanctioned application read path. ``enforce_read_boundary`` seals the
public *read* methods of the Silver, OLAP, vector and OLTP store instances so that application code which
holds a store object cannot bypass RBAC by calling ``query_table`` / ``query_df`` / ``search`` / ... directly.

Trusted paths:
  * ``trusted_access()`` - entered by SecureDataAccessService, recovery and lifecycle services.
  * Ingestion build methods (``build_from_silver``, ``build_index_from_silver``) run trusted internally,
    because the pipeline itself must read Silver to build OLAP / vector layers.

Scope/limits (honest): this is an in-process guard on store *instances*. It does not stop a process that opens
the Parquet / DuckDB / SQLite / Chroma files directly. Production needs OS/database-level permissions.
"""
from __future__ import annotations

import functools
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Optional

from src.data_governance.audit import GovernanceAuditLogger

_TRUSTED_DEPTH: ContextVar[int] = ContextVar("m3_trusted_depth", default=0)

READ_METHODS = {
    "silver": ("get_dataframe", "query_table", "get_employee_bundle"),
    "olap": ("query_df", "get_point_in_time_snapshots", "get_fairness_parity_by_shift"),
    "vector": ("search",),
    "oltp": ("get_plan_details", "get_plan_history"),
}
INTERNAL_BUILD_METHODS = {"olap": ("build_from_silver",), "vector": ("build_index_from_silver",)}


class DirectAccessDenied(PermissionError):
    """Raised when a sealed store is read outside a trusted path."""


@contextmanager
def trusted_access() -> Iterator[None]:
    token = _TRUSTED_DEPTH.set(_TRUSTED_DEPTH.get() + 1)
    try:
        yield
    finally:
        _TRUSTED_DEPTH.reset(token)


def is_trusted() -> bool:
    return _TRUSTED_DEPTH.get() > 0


def is_sealed(store: Any, kind: str) -> bool:
    """True when every guarded read method of ``store`` (kind: silver/olap/vector/oltp) is sealed."""
    return all(getattr(getattr(store, name, None), "_m3_sealed", False) for name in READ_METHODS[kind])


def probe_read_blocked(store: Any, kind: str) -> bool:
    """Live check that ``store`` refuses an untrusted read (used by the governance checkpoint).

    Calls the first guarded read method with NO arguments. A sealed method raises ``DirectAccessDenied`` before its
    arguments are looked at (and audits ``DIRECT_READ_BLOCKED``); an unsealed one raises ``TypeError`` for the missing
    arguments. Either way nothing is read. Returns True only when the seal itself refused the call.
    """
    method = getattr(store, READ_METHODS[kind][0])
    try:
        method()
    except DirectAccessDenied:
        return True
    except Exception:
        return False
    return False


def _seal(store: Any, kind: str, audit: Optional[GovernanceAuditLogger]) -> None:
    for name in READ_METHODS[kind]:
        original = getattr(store, name)
        if getattr(original, "_m3_sealed", False):
            continue

        @functools.wraps(original)
        def guarded(*args: Any, __orig: Any = original, __name: str = name, **kwargs: Any) -> Any:
            if not is_trusted():
                if audit is not None:
                    audit.emit("DIRECT_READ_BLOCKED", status="DENY", violation_codes=["READ_BOUNDARY_VIOLATION"],
                               details={"store": kind, "method": __name})
                raise DirectAccessDenied(
                    f"Direct read of {kind}.{__name} is blocked; use SecureDataAccessService."
                )
            return __orig(*args, **kwargs)

        guarded._m3_sealed = True  # type: ignore[attr-defined]
        setattr(store, name, guarded)
    for name in INTERNAL_BUILD_METHODS.get(kind, ()):
        original = getattr(store, name)
        if getattr(original, "_m3_sealed", False):
            continue

        @functools.wraps(original)
        def internal(*args: Any, __orig: Any = original, **kwargs: Any) -> Any:
            with trusted_access():
                return __orig(*args, **kwargs)

        internal._m3_sealed = True  # type: ignore[attr-defined]
        setattr(store, name, internal)


def enforce_read_boundary(
    *,
    silver: Any = None,
    olap: Any = None,
    vector: Any = None,
    oltp: Any = None,
    audit: Optional[GovernanceAuditLogger] = None,
) -> None:
    """Seal direct reads on the given store instances (idempotent)."""
    for kind, store in (("silver", silver), ("olap", olap), ("vector", vector), ("oltp", oltp)):
        if store is not None:
            _seal(store, kind, audit)
