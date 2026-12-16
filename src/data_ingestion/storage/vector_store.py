"""
Vector / Document Store (ChromaDB PersistentClient):
Indexes JDs (DS03), learning modules + rubrics (DS13 + DS15), and all unstructured
documents (DS02, DS06, DS10, DS11, DS24, DS25, DS26, DS27) into ChromaDB while
preserving `source_id` and `original_source_ref` provenance.
"""

from __future__ import annotations

import json
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import chromadb
import numpy as np
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings

from src.data_ingestion.storage.silver_store import SilverStore
from src.data_ingestion.utils.audit_logger import utc_now_iso

EMBEDDING_DIM = 384


@dataclass
class SearchHit:
    doc_chunk_id: str
    score: float
    source_id: str
    doc_type: str
    title: str
    content: str
    employee_id: Optional[str]
    original_source_ref: str
    metadata: Dict[str, Any]


def _tokenize(text: str) -> List[str]:
    words = re.findall(r"[a-z0-9_+#.-]+", text.lower())
    bigrams = [f"{words[i]}_{words[i+1]}" for i in range(len(words) - 1)]
    return words + bigrams


def _deterministic_hash_embed(text: str, idf_weights: Optional[Dict[str, float]] = None) -> List[float]:
    vec = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    tokens = _tokenize(text)
    if not tokens:
        return vec.tolist()
    counts: Dict[str, int] = {}
    for tok in tokens:
        counts[tok] = counts.get(tok, 0) + 1
    for tok, tf in counts.items():
        w = (1.0 + np.log1p(tf)) * (idf_weights.get(tok, 1.0) if idf_weights else 1.0)
        h1 = zlib.crc32(tok.encode("utf-8"))
        h2 = zlib.adler32(tok.encode("utf-8"))
        idx = h1 % EMBEDDING_DIM
        sign = 1.0 if (h2 % 2 == 0) else -1.0
        vec[idx] += sign * float(w)
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return vec.tolist()


class OfflineHybridEmbeddingFunction(EmbeddingFunction[Documents]):
    """Deterministic local EmbeddingFunction for ChromaDB (zero external model downloads)."""

    def __init__(self, idf_weights: Optional[Dict[str, float]] = None) -> None:
        self.idf_weights = idf_weights or {}

    def __call__(self, input: Documents) -> Embeddings:
        return [_deterministic_hash_embed(doc, self.idf_weights) for doc in input]

    @staticmethod
    def name() -> str:
        return "offline_hybrid_hash_v2"

    def default_space(self) -> str:
        return "cosine"

    def get_config(self) -> Dict[str, Any]:
        return {"dim": EMBEDDING_DIM}

    @staticmethod
    def build_from_config(config: Dict[str, Any]) -> "OfflineHybridEmbeddingFunction":
        return OfflineHybridEmbeddingFunction()


class VectorDocumentStore:
    """ChromaDB-backed Vector + Document retrieval store."""

    COLLECTION_NAME = "ld_knowledge_base"

    def __init__(self, vector_dir: Path) -> None:
        self.vector_dir = vector_dir
        self.chroma_dir = self.vector_dir / "chroma_db"
        self.idf_path = self.vector_dir / "vocab_idf.json"
        self.vector_dir.mkdir(parents=True, exist_ok=True)
        self.chroma_dir.mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=str(self.chroma_dir))

    def _load_idf(self) -> Dict[str, float]:
        if not self.idf_path.exists():
            return {}
        return json.loads(self.idf_path.read_text(encoding="utf-8"))

    def build_index_from_silver(self, silver: SilverStore, dataset_version: str) -> int:
        now = utc_now_iso()
        docs: List[Dict[str, Any]] = []

        # 1. Job Descriptions (DS03)
        for jd in silver.query_table("job_descriptions", "is_active = 1"):
            skills = json.loads(jd["required_skills_json"])
            text = (
                f"Job Description {jd['jd_id']} {jd['jd_version']} - {jd['role_title']} ({jd['role_level']}). "
                f"Required Skills: {', '.join(skills)}. Responsibilities: {jd['responsibilities_json']}"
            )
            docs.append(
                {
                    "id": f"VEC-DS03-{jd['jd_id']}-{jd['jd_version']}",
                    "source_id": "DS03",
                    "doc_type": "JOB_DESCRIPTION",
                    "title": f"{jd['role_title']} ({jd['jd_id']} {jd['jd_version']})",
                    "content": text,
                    "employee_id": "",
                    "original_source_ref": "DS03_job_descriptions.json",
                    "extra_meta": {"jd_id": jd["jd_id"], "jd_version": jd["jd_version"]},
                }
            )

        # 2. Learning Modules + Evaluation Rubrics (DS13 + DS15)
        rubrics = {r["module_id"]: r for r in silver.query_table("evaluation_rubric_templates")}
        for mod in silver.query_table("learning_modules"):
            rub = rubrics.get(mod["module_id"], {})
            skills = json.loads(mod["skills_covered_json"])
            text = (
                f"Module {mod['module_id']}: {mod['module_title']}. Domain: {mod['domain']}. "
                f"Skills: {', '.join(skills)}. Modality: {mod['modality']}. "
                f"Evaluation Task: {rub.get('practical_task_title', '')} - {rub.get('practical_task_spec', '')}"
            )
            docs.append(
                {
                    "id": f"VEC-DS13-{mod['module_id']}",
                    "source_id": "DS13+DS15",
                    "doc_type": "LEARNING_MODULE_AND_RUBRIC",
                    "title": f"{mod['module_id']}: {mod['module_title']}",
                    "content": text,
                    "employee_id": "",
                    "original_source_ref": "DS13_learning_module_catalogue.csv",
                    "extra_meta": {"module_id": mod["module_id"], "rubric_id": str(rub.get("rubric_id", ""))},
                }
            )

        # 3. Unstructured Documents (DS02, DS06, DS10, DS11, DS24, DS25, DS26, DS27)
        for doc in silver.query_table("unstructured_documents"):
            docs.append(
                {
                    "id": f"VEC-{doc['source_id']}-{doc['doc_id']}",
                    "source_id": doc["source_id"],
                    "doc_type": doc["doc_type"],
                    "title": doc["title"],
                    "content": f"{doc['title']}. {doc['raw_content']}",
                    "employee_id": doc.get("employee_id") or "",
                    "original_source_ref": doc["original_source_ref"],
                    "extra_meta": {"doc_id": doc["doc_id"], "source_version": doc["source_version"]},
                }
            )

        n_docs = max(len(docs), 1)
        df: Dict[str, int] = {}
        for d in docs:
            for tok in set(_tokenize(d["content"])):
                df[tok] = df.get(tok, 0) + 1
        idf_weights = {tok: float(np.log((n_docs + 1) / (cnt + 1)) + 1.0) for tok, cnt in df.items()}
        self.idf_path.write_text(json.dumps(idf_weights), encoding="utf-8")

        try:
            self.client.delete_collection(self.COLLECTION_NAME)
        except Exception:
            pass

        ef = OfflineHybridEmbeddingFunction(idf_weights=idf_weights)
        collection = self.client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
            embedding_function=ef,
        )

        if docs:
            ids = [d["id"] for d in docs]
            contents = [d["content"] for d in docs]
            metadatas = [
                {
                    "source_id": d["source_id"],
                    "doc_type": d["doc_type"],
                    "title": d["title"],
                    "employee_id": d["employee_id"],
                    "original_source_ref": d["original_source_ref"],
                    "dataset_version": dataset_version,
                    "indexed_at": now,
                    "extra_meta_json": json.dumps(d["extra_meta"]),
                }
                for d in docs
            ]
            embeddings = ef(contents)
            collection.upsert(ids=ids, documents=contents, metadatas=metadatas, embeddings=embeddings)

        return len(docs)

    def search(
        self,
        query: str,
        top_k: int = 5,
        source_id: Optional[str] = None,
        employee_id: Optional[str] = None,
    ) -> List[SearchHit]:
        idf_weights = self._load_idf()
        ef = OfflineHybridEmbeddingFunction(idf_weights=idf_weights)
        collection = self.client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
        total = collection.count()
        if total == 0:
            return []

        where_clauses: List[Dict[str, Any]] = []
        if source_id:
            where_clauses.append({"source_id": source_id})
        if employee_id:
            where_clauses.append({"$or": [{"employee_id": employee_id}, {"employee_id": ""}]})

        where_filter: Optional[Dict[str, Any]] = None
        if len(where_clauses) == 1:
            where_filter = where_clauses[0]
        elif len(where_clauses) > 1:
            where_filter = {"$and": where_clauses}

        res = collection.query(
            query_embeddings=ef([query]),
            n_results=min(top_k, total),
            where=where_filter,
            include=["documents", "metadatas", "distances"],
        )

        hits: List[SearchHit] = []
        for cid, content, meta, dist in zip(
            res.get("ids", [[]])[0],
            res.get("documents", [[]])[0],
            res.get("metadatas", [[]])[0],
            res.get("distances", [[]])[0],
        ):
            hits.append(
                SearchHit(
                    doc_chunk_id=cid,
                    score=round(1.0 - float(dist), 4),
                    source_id=str(meta.get("source_id", "")),
                    doc_type=str(meta.get("doc_type", "")),
                    title=str(meta.get("title", "")),
                    content=content,
                    employee_id=meta.get("employee_id") or None,
                    original_source_ref=str(meta.get("original_source_ref", "")),
                    metadata=json.loads(str(meta.get("extra_meta_json", "{}"))),
                )
            )
        return hits
