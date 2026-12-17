"""Answer evaluation used by the background job.

WP3 ships an *interim* evaluator built on the existing coaching engine (STAR structure and
clarity heuristics, plus optional LLM enrichment through the WP2 provider layer). It is
labelled ``rubric_version = "interim-coaching-v1"`` and ``is_verified_scoring = False``.
WP6 replaces it with versioned rubric evaluation; the job/evaluation plumbing stays the same.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.pipeline.coaching_engine import evaluate_coaching

INTERIM_RUBRIC_VERSION = "interim-coaching-v1"


@dataclass(frozen=True)
class EvaluationOutcome:
    evaluator: str
    rubric_version: str
    result: dict[str, Any]
    provider: str | None = None
    model: str | None = None


def evaluate_answer(question_text: str, answer_text: str) -> EvaluationOutcome:
    """Evaluate one text answer. Raises on unexpected errors so the job can retry."""
    coaching = evaluate_coaching(transcript=answer_text, question_prompt=question_text)
    data = coaching.model_dump(mode="json")
    result = {
        "star_analysis": data.get("star_analysis"),
        "clarity": data.get("clarity"),
        "top_strengths": data.get("top_strengths", []),
        "areas_for_improvement": data.get("areas_for_improvement", []),
        "sample_polished_excerpt": data.get("sample_polished_excerpt"),
        "evaluation_mode": data.get("evaluation_mode"),
        "is_verified_scoring": False,
        "notice": (
            "Interim feedback from structure and clarity heuristics"
            + (
                " with AI-assisted wording"
                if coaching.evaluation_mode == "external_ai_assisted"
                else ""
            )
            + ". Not a verified score of technical correctness."
        ),
    }
    return EvaluationOutcome(
        evaluator=coaching.evaluation_mode,
        rubric_version=INTERIM_RUBRIC_VERSION,
        result=result,
    )
