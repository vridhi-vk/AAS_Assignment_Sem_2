"""Exports Section 4 artifacts: feature registry JSON + store DDL (``schemas/``) and the metadata document (``docs/``)."""
from __future__ import annotations

from pathlib import Path
from typing import Dict

from .common import FEATURE_VERSION, REPO_ROOT
from .registry import FeatureMetadataRegistry
from .store import OFFLINE_DUCKDB_DDL, ONLINE_SQLITE_DDL


def export_member4_artifacts(project_root: Path = REPO_ROOT) -> Dict[str, str]:
    """Write ``schemas/feature_registry.json`` and ``schemas/feature_store_schema.sql``; return relative paths."""
    registry = FeatureMetadataRegistry(feature_version=FEATURE_VERSION)
    written: Dict[str, str] = {}

    reg_path = project_root / "schemas" / "feature_registry.json"
    registry.save_json(reg_path)
    written["feature_registry_json"] = reg_path.relative_to(project_root).as_posix()

    ddl_path = project_root / "schemas" / "feature_store_schema.sql"
    ddl_path.parent.mkdir(parents=True, exist_ok=True)
    ddl_path.write_text(
        "-- Unified Feature Store DDL (Offline DuckDB + Online SQLite WAL)\n"
        "-- Owner: Member 4 (Feature Engineering & Unified Feature Store)\n\n"
        + OFFLINE_DUCKDB_DDL.strip() + "\n\n" + ONLINE_SQLITE_DDL.strip() + "\n",
        encoding="utf-8",
    )
    written["feature_store_schema_sql"] = ddl_path.relative_to(project_root).as_posix()

    doc_path = project_root / "docs" / "member4_feature_metadata.md"
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(registry.to_markdown_document(), encoding="utf-8")
    written["feature_metadata_markdown"] = doc_path.relative_to(project_root).as_posix()
    return written
