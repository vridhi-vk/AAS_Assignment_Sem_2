"""
Application composition root.

``build_secured_application`` is the sanctioned way to assemble the running system (demos, API/UI entry
points). It always constructs the Member 2 pipeline with the Member 3 read boundary enforced, wires the
``SecureDataAccessService`` over every store, and refuses to return if any store is left unsealed.

Ingestion and storage-writing still work: the pipeline reads Silver internally through trusted paths.
Library code and unit tests may build ``Member2IngestionPipeline`` directly (boundary opt-in); application
entry points must not.

Limit (honest): the boundary is an in-process guard. It does not stop direct filesystem or external database
access to the Parquet / DuckDB / SQLite / Chroma files; production needs OS/database permissions.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from src.data_ingestion.ingestion.pipeline import Member2IngestionPipeline
from src.data_governance import Member3QualityGate
from src.data_governance.read_boundary import is_sealed
from src.data_governance.secure_access import SecureDataAccessService


@dataclass
class SecuredApplication:
    pipeline: Member2IngestionPipeline
    access: SecureDataAccessService
    gate: Any

    def run(self, dataset_version: str = "v2.0.0", **kwargs: Any) -> dict:
        """Run ingestion through the configured quality gate."""
        return self.pipeline.run(dataset_version=dataset_version, validation_gate=self.gate, **kwargs)


def build_secured_application(
    project_root: Path,
    *,
    gate: Any = None,
    assessment_assignments: Optional[Mapping[str, Iterable[str]]] = None,
) -> SecuredApplication:
    root = Path(project_root)
    gate = gate if gate is not None else Member3QualityGate(root / "logs" / "member3_quality_gate.jsonl")
    pipeline = Member2IngestionPipeline(root, enforce_read_boundary=True)
    access = SecureDataAccessService.from_pipeline(pipeline, assessment_assignments=assessment_assignments)
    stores = {"silver": pipeline.silver, "olap": pipeline.olap, "vector": pipeline.vector_store, "oltp": pipeline.oltp}
    unsealed = [kind for kind, store in stores.items() if not is_sealed(store, kind)]
    if unsealed:
        raise RuntimeError(f"Read boundary is not enforced for: {', '.join(unsealed)}")
    return SecuredApplication(pipeline=pipeline, access=access, gate=gate)
