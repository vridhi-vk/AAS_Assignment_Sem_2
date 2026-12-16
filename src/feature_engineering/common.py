from __future__ import annotations

from src.data_ingestion.storage.vector_store import _deterministic_hash_embed  # shared with Member 2 (no copied embedding)

import json
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import numpy as np




REPO_ROOT = Path(__file__).resolve().parents[2]  # <repo>/src/feature_engineering/common.py -> <repo>

# =============================================================================
# 1. CONSTANTS, CANONICAL SKILL NORMALIZATION & EXCEPTIONS
# =============================================================================

FEATURE_VERSION = "1.0.0"
SCHEMA_VERSION = "0.1.0"
DEFAULT_DEMO_AS_OF = "2026-12-07T09:00:00Z"
DEFAULT_LOOKAHEAD_DAYS = 30

# Post-outcome / target-leakage fields that MUST NEVER enter feature computation
# Record fields that describe a computation, not the feature VALUES. They are excluded from the content-addressed
# snapshot id and from the immutability comparison, so recomputing unchanged data (a new run, a new clock reading,
# a different execution path) reuses the existing snapshot instead of appending a duplicate training row.
#   computed_at / execution_mode : when and by which path (batch vs online) it was computed
#   source_record_ids            : lineage (bronze ids embed the ingestion run id), recorded by the first writer
SNAPSHOT_NON_VALUE_FIELDS: frozenset[str] = frozenset({"computed_at", "execution_mode", "source_record_ids"})

FORBIDDEN_LEAKAGE_FIELDS: frozenset[str] = frozenset(
    {
        "post_score",
        "passed",
        "skill_lift_delta",
        "promotion_nominated",
        "promotion_outcome",
        "promotion_approved",
        "poc_outcome",
        "post_training_score",
        "final_rubric_score",
        "future_rating",
    }
)

# Protected fairness attributes: strictly isolated from competency/readiness scoring
FAIRNESS_PROTECTED_SCHEDULE_FIELDS: frozenset[str] = frozenset(
    {
        "shift_pattern",
        "approved_leave",
        "leave_windows",
        "has_upcoming_approved_leave",
        "weekly_available_learning_hours",
        "baseline_weekly_learning_hours",
        "min_upcoming_weekly_hours",
        "high_load_windows",
    }
)

# Canonical skill alias normalization dictionary (aligned with DS01..DS14 & LLD Section 05)
SKILL_ALIASES: Dict[str, str] = {
    "python": "Python",
    "python 3": "Python",
    "python 3.11": "Python",
    "python scripting": "Python",
    "sql": "SQL",
    "sql server": "SQL",
    "ml": "ML",
    "machine learning": "ML",
    "mlops": "ML",
    "git": "Git",
    "git ci": "Git",
    "git commit-lint": "Git",
    "docker": "Docker",
    "docker compose": "Docker",
    "containers": "Docker",
    "rest": "REST APIs",
    "rest api": "REST APIs",
    "rest apis": "REST APIs",
    "system design": "System Design",
    "distributed system design": "System Design",
    "architecture": "System Design",
    "leadership": "Leadership",
    "technical leadership": "Leadership",
    "cross-team leadership": "Leadership",
    "cloud": "Cloud",
    "cloud architecture": "Cloud",
    "multi-region cloud": "Cloud",
    "c#": "C#",
    "csharp": "C#",
    ".net": ".NET",
    ".net core": ".NET",
    "dotnet": ".NET",
    "langchain": "LangChain",
    "langchain lcel": "LangChain",
    "rag": "LangChain",
    "gcp": "GCP",
    "gcp vertex ai": "GCP",
    "vertex ai": "GCP",
    "cloud run": "GCP",
    "dvc": "DVC",
    "fastapi": "Python",
}

CANONICAL_SKILL_IDS: Dict[str, str] = {
    "Python": "SK-PYTHON",
    "SQL": "SK-SQL",
    "ML": "SK-ML",
    "Git": "SK-GIT",
    "Docker": "SK-DOCKER",
    "REST APIs": "SK-REST-API",
    "System Design": "SK-SYSTEM-DESIGN",
    "Leadership": "SK-LEADERSHIP",
    "Cloud": "SK-CLOUD",
    "C#": "SK-CSHARP",
    ".NET": "SK-DOTNET",
    "LangChain": "SK-LANGCHAIN",
    "GCP": "SK-GCP",
    "DVC": "SK-DVC",
}

SCENARIO_NORMALIZATION: Dict[str, str] = {
    "ONBOARDING": "onboarding",
    "onboarding": "onboarding",
    "PROMOTION": "promotion",
    "promotion": "promotion",
    "POC_SHIFT": "poc_shift",
    "poc_shift": "poc_shift",
    "HISTORICAL": "historical",
    "historical": "historical",
}


class FeatureEngineeringError(RuntimeError):
    """Base error for Member 4 feature engineering and store operations."""


class LeakageViolationError(FeatureEngineeringError):
    """Raised when future timestamps or forbidden post-outcome fields are injected."""


class PointInTimeUnavailableError(LeakageViolationError):
    """Raised when an input needed at the cut-off only exists in a version newer than the cut-off (e.g. the
    employee profile was recorded after ``as_of``). Computing anyway would leak later state into a backtest."""


class PrerequisiteCycleError(FeatureEngineeringError):
    """Raised when DS14 module prerequisite definitions contain a dependency cycle."""


class SkewParityError(FeatureEngineeringError):
    """Raised when offline and online feature computations diverge."""


class FairnessViolationError(FeatureEngineeringError):
    """Raised when shift pattern or approved leave alters competency/readiness scores."""


# =============================================================================
# 2. UTILITY HELPERS (DETERMINISTIC PARSING, TIMESTAMPS & EMBEDDINGS)
# =============================================================================

def parse_utc_timestamp(value: Union[str, datetime, date, None]) -> Optional[datetime]:
    """Parse ISO-8601 string, date, or datetime into timezone-aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    raw = str(value).strip()
    if not raw:
        return None
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        dt = datetime.strptime(raw, "%Y-%m-%d")
        return dt.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def format_utc_iso(value: Union[str, datetime, date]) -> str:
    """Format timestamp consistently as UTC ISO-8601 string with Z suffix."""
    dt = parse_utc_timestamp(value)
    if dt is None:
        raise ValueError(f"Invalid timestamp: {value!r}")
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_date(value: Union[str, date, datetime, None]) -> Optional[date]:
    """Extract YYYY-MM-DD calendar date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    return date.fromisoformat(raw[:10])


def safe_json_list(value: Any) -> List[Any]:
    """Parse a JSON array string, pipe-delimited string, or native Python list safely."""
    if value is None:
        return []
    if isinstance(value, float) and math.isnan(value):
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    text = str(value).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            pass
    if "|" in text:
        return [part.strip() for part in text.split("|") if part.strip()]
    return [text]


def normalize_skill(skill_name: str) -> str:
    """Normalize skill aliases to canonical display names defined in DS01..DS14."""
    cleaned = re.sub(r"\s+", " ", str(skill_name).strip())
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered in SKILL_ALIASES:
        return SKILL_ALIASES[lowered]
    return cleaned


def canonical_skill_id(skill_name: str) -> str:
    """Convert canonical skill name into LLD-compliant SK-* identifier."""
    norm = normalize_skill(skill_name)
    if norm in CANONICAL_SKILL_IDS:
        return CANONICAL_SKILL_IDS[norm]
    slug = re.sub(r"[^A-Z0-9]+", "-", norm.upper()).strip("-")
    return f"SK-{slug or 'UNKNOWN'}"


def compute_deterministic_cosine_similarity(text_a: str, text_b: str) -> float:
    """
    Cosine similarity over Member 2's own deterministic hash embedding
    (``src.data_ingestion.storage.vector_store._deterministic_hash_embed``), imported rather than copied so the feature
    store and the vector store can never drift apart. No external model, so offline and online agree.
    """
    if not text_a.strip() or not text_b.strip():
        return 0.0
    va = np.asarray(_deterministic_hash_embed(text_a), dtype=np.float32)
    vb = np.asarray(_deterministic_hash_embed(text_b), dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom == 0.0:
        return 0.0
    sim = float(np.dot(va, vb) / denom)
    return round(max(0.0, min(1.0, sim)), 4)


