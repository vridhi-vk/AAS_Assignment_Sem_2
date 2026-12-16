"""
Member 3 privacy scrubbing and sensitive-field classification.

Scope and honest limitations
----------------------------
* Detection is pattern/key based (regular expressions + known field names). It is
  NOT a general-purpose NER or DLP engine. Unusual address formats, obfuscated values
  and PII that has no recognisable lexical shape will not be detected.
* Person names are NOT masked generically (that would destroy legitimate competency
  content). The only name masking is targeted: the record owner's *own* name (taken from
  the DS01 profile) is masked in free text of that employee's records. Other people's names
  (mentors, tech leads, peers) are not detected.
* Masking is irreversible: the scrubbed payload never carries a reversible token.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

# --------------------------------------------------------------------------
# Detection patterns. The first four are the original gate patterns (unchanged).
# --------------------------------------------------------------------------
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
# Spaced/hyphenated mobile numbers ("+91 98765 43210", "mobile: 98765-43210") need a cue, otherwise
# salary/ID ranges such as "60000 80000" would be masked.
PHONE_SPACED_RE = re.compile(
    r"(?:\+91[\s-]?|\b(?:phone|mobile|mob|tel|call|contact|whatsapp)\b[^\d\n]{0,12})[6-9]\d{4}[\s-]?\d{5}(?!\d)", re.I
)
_NAME_STOPWORDS = frozenset({"the", "and", "for", "dr", "mr", "mrs", "ms", "new", "hire"})
PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I)
AADHAAR_RE = re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")

# Additional identifiers: only matched with an explicit lexical cue to keep
# false positives on legitimate competency text low.
_DATE_TOKEN = (
    r"(?:\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+\d{4}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})"
)
DOB_RE = re.compile(
    r"\b(?:d\.?o\.?b\.?|date\s+of\s+birth|birth\s*date|born\s+on)\s*(?:is|:|-)?\s*" + _DATE_TOKEN,
    re.I,
)
ADDRESS_RE = re.compile(
    r"(?:\b(?:home|permanent|residential|current|correspondence|personal|postal)\s+address\s*(?:is|:|-)\s*[^\n;]{6,}"
    r"|\b(?:residing|resides|lives|living)\s+at\s+[^\n;]{6,}"
    r"|\b\d{1,4}[A-Za-z]?[,\s]+[A-Za-z0-9 .'-]{2,40}?\b(?:road|rd\.?|street|st\.?|lane|nagar|colony|layout|"
    r"avenue|apartments?|society|flat)\b[^\n.;]{0,60}"
    r"|\b(?:pin\s*code|pincode|pin|zip)\s*(?:is|:|-)?\s*[1-9]\d{5}\b)",
    re.I,
)
PASSPORT_RE = re.compile(r"\bpassport(?:\s*(?:no\.?|number|#))?\s*(?:is|:|-)?\s*[A-Z]\d{7}\b", re.I)
BANK_ACCOUNT_RE = re.compile(
    r"\b(?:bank\s+)?(?:account|a/c|acct)\s*(?:no\.?|number|#)?\s*(?:is|:|-)?\s*\d{9,18}\b", re.I
)
IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")

PII_PATTERNS = (
    ("EMAIL", EMAIL_RE),
    # Context-cued identifiers run before bare-number patterns so e.g. a labelled 12-digit
    # bank account is not mislabelled as an Aadhaar number.
    ("DOB", DOB_RE),
    ("PASSPORT", PASSPORT_RE),
    ("BANK_ACCOUNT", BANK_ACCOUNT_RE),
    ("PHONE", PHONE_RE),
    ("PHONE", PHONE_SPACED_RE),
    ("PAN", PAN_RE),
    ("AADHAAR", AADHAAR_RE),
    ("IFSC", IFSC_RE),
    ("ADDRESS", ADDRESS_RE),
)

# Field names whose *value* is personal data regardless of content shape.
KEYED_PII = {
    "email": "EMAIL", "email_address": "EMAIL", "personal_email": "EMAIL",
    "phone": "PHONE", "mobile": "PHONE", "mobile_number": "PHONE",
    "phone_number": "PHONE", "contact_number": "PHONE",
    "pan": "PAN", "pan_number": "PAN",
    "aadhaar": "AADHAAR", "aadhaar_number": "AADHAAR",
    "dob": "DOB", "date_of_birth": "DOB", "birth_date": "DOB",
    "address": "ADDRESS", "home_address": "ADDRESS", "permanent_address": "ADDRESS",
    "residential_address": "ADDRESS", "current_address": "ADDRESS",
    "passport": "PASSPORT", "passport_number": "PASSPORT",
    "bank_account": "BANK_ACCOUNT", "bank_account_number": "BANK_ACCOUNT",
    "account_number": "BANK_ACCOUNT", "ifsc": "IFSC", "ifsc_code": "IFSC",
}

# Free-text style fields that must never be written to logs verbatim.
SENSITIVE_KEYS = {
    "display_name", "raw_notes", "reviewer_comments", "notes", "raw_content",
    "positives", "improvement_areas", "strengths", "comments", "content",
}

# --------------------------------------------------------------------------
# Sensitivity classification
# --------------------------------------------------------------------------
PUBLIC_INTERNAL = "PUBLIC_INTERNAL"
EMPLOYEE_PERSONAL = "EMPLOYEE_PERSONAL"
CONFIDENTIAL_HR = "CONFIDENTIAL_HR"
HIGHLY_RESTRICTED = "HIGHLY_RESTRICTED"

HANDLING_POLICY: dict[str, dict[str, Any]] = {
    PUBLIC_INTERNAL: {
        "description": "Business/catalogue information with no personal data (JDs, modules, rubrics).",
        "scrub_patterns": True, "log_values": True,
        "authorized_roles": ("EMPLOYEE", "MANAGER", "LD_PARTNER", "SME_REVIEWER", "ADMIN"),
    },
    EMPLOYEE_PERSONAL: {
        "description": "Personal data of an employee (name, contact, identity numbers, DOB, address).",
        "scrub_patterns": True, "log_values": False,
        "authorized_roles": ("EMPLOYEE", "MANAGER", "ADMIN"),
    },
    CONFIDENTIAL_HR: {
        "description": "HR evaluative data (appraisal ratings, 360 feedback, schedule/leave, skills).",
        "scrub_patterns": True, "log_values": False,
        "authorized_roles": ("MANAGER", "LD_PARTNER", "ADMIN"),
    },
    HIGHLY_RESTRICTED: {
        "description": "Interview notes and promotion nomination/assessment evidence.",
        "scrub_patterns": True, "log_values": False,
        "authorized_roles": ("MANAGER", "ADMIN"),
    },
}

FIELD_CLASSIFICATION: dict[str, str] = {
    # Employee personal
    "display_name": EMPLOYEE_PERSONAL, "email": EMPLOYEE_PERSONAL, "phone": EMPLOYEE_PERSONAL,
    "mobile": EMPLOYEE_PERSONAL, "pan": EMPLOYEE_PERSONAL, "aadhaar": EMPLOYEE_PERSONAL,
    "dob": EMPLOYEE_PERSONAL, "date_of_birth": EMPLOYEE_PERSONAL, "address": EMPLOYEE_PERSONAL,
    "passport": EMPLOYEE_PERSONAL, "bank_account": EMPLOYEE_PERSONAL, "hire_date": EMPLOYEE_PERSONAL,
    # Confidential HR
    "manager_id": CONFIDENTIAL_HR, "weekly_learning_hours": CONFIDENTIAL_HR,
    "weekly_available_hours": CONFIDENTIAL_HR, "load_severity": CONFIDENTIAL_HR,
    "overall_rating": CONFIDENTIAL_HR, "positives": CONFIDENTIAL_HR, "improvement_areas": CONFIDENTIAL_HR,
    "existing_skills": CONFIDENTIAL_HR, "pre_score": CONFIDENTIAL_HR, "post_score": CONFIDENTIAL_HR,
    "mentor_notes": CONFIDENTIAL_HR,
    # Highly restricted (interview / promotion)
    "raw_notes": HIGHLY_RESTRICTED, "reviewer_comments": HIGHLY_RESTRICTED,
    "appraisal_rating": HIGHLY_RESTRICTED, "promotion_nominated": HIGHLY_RESTRICTED,
    "development_gaps": HIGHLY_RESTRICTED, "visibility_scope": CONFIDENTIAL_HR,
}


def classify_field(name: str) -> str:
    """Return the sensitivity class of a field name (business fields default to PUBLIC_INTERNAL)."""
    return FIELD_CLASSIFICATION.get(str(name).strip().lower(), PUBLIC_INTERNAL)


def classify_payload(payload: Any, path: str = "$") -> dict[str, str]:
    """Map every non-public field path in a (nested) payload to its sensitivity class."""
    found: dict[str, str] = {}
    if isinstance(payload, dict):
        for key, value in payload.items():
            level = classify_field(key)
            child_path = f"{path}.{key}"
            if level != PUBLIC_INTERNAL:
                found[child_path] = level
            found.update(classify_payload(value, child_path))
    elif isinstance(payload, (list, tuple)):
        for idx, value in enumerate(payload):
            found.update(classify_payload(value, f"{path}[{idx}]"))
    return found


# --------------------------------------------------------------------------
# Scrubbing
# --------------------------------------------------------------------------
def name_pattern(names: Iterable[str]) -> Optional["re.Pattern[str]"]:
    """
    Case-sensitive, whole-word pattern for a record owner's own name (full name and each name part >= 3 letters).
    Case-sensitivity keeps ordinary lower-case words ("malformed") from being masked by a coincidental surname.
    """
    parts: set[str] = set()
    for name in names:
        if not isinstance(name, str) or not name.strip():
            continue
        parts.add(" ".join(name.split()))
        parts.update(tok for tok in re.findall(r"[A-Za-z][A-Za-z'-]{2,}", name) if tok.lower() not in _NAME_STOPWORDS)
    if not parts:
        return None
    ordered = sorted(parts, key=len, reverse=True)
    return re.compile(r"(?<![A-Za-z])(?:" + "|".join(re.escape(p) for p in ordered) + r")(?![A-Za-z])")


def scrub(
    value: Any, path: str = "$", names: Optional["re.Pattern[str]"] = None
) -> tuple[Any, list[str], list[str]]:
    """
    Recursively mask PII; return (scrubbed value, masked paths, masked PII types).

    ``names`` (from ``name_pattern``) additionally masks the record owner's own name in free text. The
    ``display_name`` field itself is a structured, access-controlled field and is not rewritten by this pass.
    """
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        paths: list[str] = []
        types: list[str] = []
        for key, child in value.items():
            key_token = str(key).strip().lower()
            if key_token in KEYED_PII and child is not None and str(child).strip():
                kind = KEYED_PII[key_token]
                result[key] = f"[REDACTED_{kind}]"
                paths.append(f"{path}.{key}")
                types.append(kind)
                continue
            cleaned, child_paths, child_types = scrub(
                child, f"{path}.{key}", None if key_token == "display_name" else names)
            result[key] = cleaned
            paths.extend(child_paths)
            types.extend(child_types)
        return result, paths, types
    if isinstance(value, (list, tuple, set, frozenset)):
        items: list[Any] = []
        paths = []
        types = []
        for idx, child in enumerate(value):
            cleaned, child_paths, child_types = scrub(child, f"{path}[{idx}]", names)
            items.append(cleaned)
            paths.extend(child_paths)
            types.extend(child_types)
        return items, paths, types
    if not isinstance(value, str):
        return value, [], []

    cleaned = value
    paths = []
    types = []
    for kind, pattern in PII_PATTERNS:
        if pattern.search(cleaned):
            cleaned = pattern.sub(f"[REDACTED_{kind}]", cleaned)
            paths.append(path)
            types.append(kind)
    if names is not None and names.search(cleaned):
        cleaned = names.sub("[REDACTED_NAME]", cleaned)
        paths.append(path)
        types.append("PERSON_NAME")
    return cleaned, paths, types


def redact_text(text: Any) -> str:
    """Mask PII in an arbitrary string (used for exception/log messages)."""
    return scrub(str(text))[0]


def sanitize_for_log(value: Any) -> Any:
    """
    Make a structure safe for audit/log output: PII patterns are masked and
    free-text HR fields are omitted entirely (values never reach logs).
    """
    if isinstance(value, dict):
        safe: dict[Any, Any] = {}
        for key, child in value.items():
            if str(key).strip().lower() in SENSITIVE_KEYS or str(key).strip().lower() in KEYED_PII:
                safe[key] = "[OMITTED]"
            else:
                safe[key] = sanitize_for_log(child)
        return safe
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize_for_log(child) for child in value]
    if isinstance(value, str):
        return redact_text(value)
    return value
