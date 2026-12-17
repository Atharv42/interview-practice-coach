"""Static vocabularies for question metadata (types, lifecycles, provenance, competencies)."""

from __future__ import annotations

QUESTION_TYPES = ("behavioral", "technical", "system_design", "leadership", "hr")
DIFFICULTIES = ("junior", "mid", "senior", "staff")
LIFECYCLES = ("draft", "approved", "retired")

# Provenance of a question row.
APPROVED_BANK = "approved_bank"  # curated bank shipped with the product
GENERATED = "generated"  # produced by the LLM generator for one owner, grounding-checked
USER_ENTERED = "user_entered"  # typed by the owner

# Interview type -> question types it draws from (mirrors the v1 CATEGORY_MAP).
INTERVIEW_TYPE_MAP: dict[str, tuple[str, ...]] = {
    "behavioral": ("behavioral",),
    "technical": ("technical",),
    "system_design": ("system_design",),
    "leadership": ("leadership",),
    "mixed": ("behavioral", "technical", "system_design", "leadership"),
}

DEFAULT_COMPETENCIES: dict[str, list[str]] = {
    "behavioral": ["communication", "ownership", "collaboration"],
    "technical": ["technical_depth", "problem_solving"],
    "system_design": ["architecture", "trade_off_analysis", "scalability"],
    "leadership": ["leadership", "stakeholder_management", "mentoring"],
    "hr": ["motivation", "role_fit"],
}

DEFAULT_DURATION_SECONDS = {
    "behavioral": 120,
    "technical": 150,
    "system_design": 240,
    "leadership": 150,
    "hr": 90,
}


def rubric_ref(question_type: str) -> str:
    """Rubric configs are versioned in WP6; questions reference them by type and version."""
    return f"{question_type}-v1"
