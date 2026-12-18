"""Question planning for v2 interviews from the DB-backed question bank (WP5).

Order of preference:
1. ``question_ids`` chosen explicitly by the candidate (in their order);
2. the owner's approved questions generated for the interview's job context;
3. the shared approved bank, closest difficulty first, categories interleaved.
"""

from __future__ import annotations

import random
from typing import Any

from app.questions.metadata import INTERVIEW_TYPE_MAP

CATEGORY_MAP: dict[str, list[str]] = {k: list(v) for k, v in INTERVIEW_TYPE_MAP.items()}
DIFFICULTY_ORDER = ["junior", "mid", "senior", "staff"]


def _difficulty_distance(question_difficulty: str | None, target: str | None) -> int:
    if not target or question_difficulty not in DIFFICULTY_ORDER:
        return 0
    return abs(DIFFICULTY_ORDER.index(question_difficulty) - DIFFICULTY_ORDER.index(target))


def _registry_pool() -> list[dict[str, Any]]:
    """Fallback pool when no repository is supplied (unit use); same rows the DB seeds."""
    from app.pipeline.question_bank import QUESTION_REGISTRY

    return [
        {
            "question_id": q.id,
            "text": q.title,
            "question_type": q.category,
            "difficulty": q.difficulty,
            "context_hint": q.context_hint,
            "provenance": "approved_bank",
            "owner_id": None,
        }
        for q in QUESTION_REGISTRY
    ]


def plan_item(q: dict[str, Any]) -> dict[str, Any]:
    return {
        "question_id": q["question_id"],
        "question_text": q["text"],
        "category": q["question_type"],
        "difficulty": q.get("difficulty"),
        "context_hint": q.get("context_hint") or "",
        "provenance": q["provenance"],
        "target_duration_seconds": q.get("target_duration_seconds"),
    }


def plan_questions(
    interview_type: str,
    difficulty: str | None,
    count: int,
    seed: str,
    *,
    bank: list[dict[str, Any]] | None = None,
    preferred: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Pick up to ``count`` questions: ``preferred`` first, then the bank.

    Deterministic for a given seed (the interview id) so a plan can be reproduced in tests and
    audits. Returns fewer items than requested when fewer questions match.
    """
    categories = CATEGORY_MAP.get(interview_type, CATEGORY_MAP["mixed"])
    pool_rows = _registry_pool() if bank is None else bank
    ordered: list[dict[str, Any]] = []
    used: set[str] = set()
    for q in preferred or []:
        if len(ordered) < count and q["question_id"] not in used:
            ordered.append(q)
            used.add(q["question_id"])

    rng = random.Random(seed)
    by_category: dict[str, list[dict[str, Any]]] = {}
    for cat in categories:
        pool = [q for q in pool_rows if q["question_type"] == cat and q["question_id"] not in used]
        rng.shuffle(pool)
        pool.sort(key=lambda q: _difficulty_distance(q.get("difficulty"), difficulty))
        by_category[cat] = pool

    while any(by_category.values()) and len(ordered) < count:
        for cat in categories:
            if by_category[cat] and len(ordered) < count:
                ordered.append(by_category[cat].pop(0))

    return [plan_item(q) for q in ordered]
