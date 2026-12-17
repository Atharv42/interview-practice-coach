"""Question planning for v2 interviews from the approved question bank (WP5 adds generation)."""

from __future__ import annotations

import random
from typing import Any

from app.pipeline.question_bank import QUESTION_REGISTRY

CATEGORY_MAP: dict[str, list[str]] = {
    "behavioral": ["behavioral"],
    "technical": ["technical"],
    "system_design": ["system_design"],
    "leadership": ["leadership"],
    "mixed": ["behavioral", "technical", "system_design", "leadership"],
}
DIFFICULTY_ORDER = ["junior", "mid", "senior", "staff"]


def _difficulty_distance(question_difficulty: str, target: str | None) -> int:
    if not target or question_difficulty not in DIFFICULTY_ORDER:
        return 0
    return abs(DIFFICULTY_ORDER.index(question_difficulty) - DIFFICULTY_ORDER.index(target))


def plan_questions(
    interview_type: str, difficulty: str | None, count: int, seed: str
) -> list[dict[str, Any]]:
    """Pick up to ``count`` bank questions: closest difficulty first, categories interleaved.

    Deterministic for a given seed (the interview id) so a plan can be reproduced in tests and
    audits. Returns fewer items than requested when the bank has fewer matching questions.
    """
    categories = CATEGORY_MAP.get(interview_type, CATEGORY_MAP["mixed"])
    rng = random.Random(seed)
    by_category: dict[str, list] = {}
    for cat in categories:
        pool = [q for q in QUESTION_REGISTRY if q.category == cat]
        rng.shuffle(pool)
        pool.sort(key=lambda q: _difficulty_distance(q.difficulty, difficulty))
        by_category[cat] = pool

    ordered = []
    while any(by_category.values()) and len(ordered) < count:
        for cat in categories:
            if by_category[cat] and len(ordered) < count:
                ordered.append(by_category[cat].pop(0))

    return [
        {
            "question_id": q.id,
            "question_text": q.title,
            "category": q.category,
            "difficulty": q.difficulty,
            "context_hint": q.context_hint,
            "provenance": "approved_bank",
        }
        for q in ordered
    ]
