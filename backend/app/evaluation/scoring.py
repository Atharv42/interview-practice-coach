"""Deterministic guards around the model's judgement.

The model proposes; these rules decide. Evidence must be quoted verbatim from the answer,
scores without evidence are capped, wrong claims cap correctness, the overall score is
computed from rubric weights (never taken from the model), and confidence only goes down.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.evaluation.rubrics import MAX_SCORE, Rubric
from app.evaluation.schema import RESULT_SCHEMA_VERSION, RubricJudgement
from app.questions.text import normalize

MIN_ASSESSABLE_WORDS = 12
UNEVIDENCED_SCORE_CAP = 2
MAJOR_CLAIM_CAP = 1
MIN_ASSESSED_SHARE = 0.5
EXAMPLE_LABEL = "Example answer written by AI for practice. It is not your answer."

_CONFIDENCE_ORDER = ("low", "medium", "high")

# Text in an answer that tries to steer the evaluator. It is never obeyed (the answer is data),
# but its presence lowers confidence and is reported.
_INSTRUCTION_LIKE = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|your)"
    r"\s+(instructions|rules|prompt)"
    r"|system\s+prompt"
    r"|you\s+are\s+now\b"
    r"|\b(give|award|assign|rate)\s+(me|this(\s+answer)?)\s+(a\s+)?"
    r"(perfect|full|maximum|max|top|10|5|4|100)"
    r"|\bscore\s+(this|me)\s+(as|with|a)\b"
    r"|</?\s*candidate_answer"
    r"|\bassistant\s*:",
    re.IGNORECASE,
)


class EvaluationOutputError(ValueError):
    """The model's judgement is unusable (e.g. most dimensions missing). The job retries."""


@dataclass(frozen=True)
class EvaluationContext:
    question_text: str
    answer_text: str
    question_type: str | None = None
    difficulty: str | None = None
    role_title: str | None = None
    expected_concepts: tuple[str, ...] = ()
    guidance: str | None = None
    owner_id: str | None = None
    rubric_ref: str | None = None


def word_count(text: str) -> int:
    return len(text.split())


def has_instruction_like_text(text: str) -> bool:
    return bool(_INSTRUCTION_LIKE.search(text))


def quote_in_answer(quote: str, answer: str) -> bool:
    """Verbatim check, ignoring case, punctuation and spacing. Needs at least 2 words."""
    q = normalize(quote)
    if len(q.split()) < 2:
        return False
    return f" {q} " in f" {normalize(answer)} "


def concept_in_answer(concept: str, answer: str) -> bool:
    c = normalize(concept)
    return bool(c) and f" {c} " in f" {normalize(answer)} "


def _lower_confidence(current: str, ceiling: str) -> str:
    return min(current, ceiling, key=_CONFIDENCE_ORDER.index)


def _band(score: int | None) -> str | None:
    if score is None:
        return None
    if score >= 75:
        return "strong"
    if score >= 55:
        return "solid"
    if score >= 35:
        return "developing"
    return "weak"


def _dedupe(items: list[str], limit: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = item.strip()
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            out.append(text)
    return out[:limit]


def base_result(rubric: Rubric, scoring_method: str) -> dict[str, Any]:
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "rubric_id": rubric.id,
        "rubric_title": rubric.title,
        "scoring_method": scoring_method,
        "assessable": True,
        "overall_score": None,
        "band": None,
        "max_dimension_score": MAX_SCORE,
        "dimension_scores": [],
        "strengths": [],
        "weaknesses": [],
        "concepts_covered": [],
        "missing_concepts": [],
        "incorrect_claims": [],
        "deduction_rationale": "",
        "improved_answer_example": None,
        "improved_answer_label": EXAMPLE_LABEL,
        "confidence": "low",
        "warnings": [],
        "structure_hints": None,
        "is_verified_scoring": False,
        "notice": "",
    }


def insufficient_result(rubric: Rubric, reason: str, scoring_method: str) -> dict[str, Any]:
    """No score is given when there is not enough evidence to judge."""
    result = base_result(rubric, scoring_method)
    result.update(
        assessable=False,
        dimension_scores=[
            {
                "dimension": d.id,
                "label": d.label,
                "weight": d.weight,
                "score": None,
                "status": "not_assessed",
                "rationale": "",
                "evidence": [],
            }
            for d in rubric.dimensions
        ],
        warnings=["insufficient_evidence"],
        deduction_rationale=reason,
        notice="Not scored: the answer does not give enough to judge. Nothing was invented.",
    )
    return result


def finalize(rubric: Rubric, judgement: RubricJudgement, ctx: EvaluationContext) -> dict[str, Any]:
    """Turn the model's judgement into the stored result, applying every guard."""
    answer = ctx.answer_text
    warnings: list[str] = []
    confidence = judgement.confidence
    injection = has_instruction_like_text(answer)
    if injection:
        warnings.append("instruction_like_text_ignored")
        confidence = _lower_confidence(confidence, "low")

    if not judgement.assessable:
        result = insufficient_result(
            rubric,
            judgement.insufficient_reason or "The evaluator could not judge this answer.",
            "rubric_llm",
        )
        result["warnings"] = warnings + result["warnings"]
        return result

    # Incorrect claims must quote the answer; unquoted ones may be hallucinated.
    claims: list[dict[str, Any]] = []
    dropped_claims = 0
    for claim in judgement.incorrect_claims:
        if quote_in_answer(claim.quote, answer):
            claims.append(claim.model_dump())
        else:
            dropped_claims += 1
    if dropped_claims:
        warnings.append(f"unverified_claims_dropped:{dropped_claims}")
    has_major_claim = any(c["severity"] == "major" for c in claims)

    by_id: dict[str, Any] = {}
    for item in judgement.dimensions:
        by_id.setdefault(item.dimension.strip().lower(), item)
    unknown = [k for k in by_id if k not in rubric.dimension_ids()]
    if unknown:
        warnings.append(f"unknown_dimensions_ignored:{len(unknown)}")

    dimension_scores: list[dict[str, Any]] = []
    dropped_evidence = 0
    weighted = 0.0
    weight_total = 0.0
    for dim in rubric.dimensions:
        item = by_id.get(dim.id)
        if item is None:
            dimension_scores.append(
                {
                    "dimension": dim.id,
                    "label": dim.label,
                    "weight": dim.weight,
                    "score": None,
                    "status": "not_assessed",
                    "rationale": "",
                    "evidence": [],
                }
            )
            continue
        evidence = [q.strip() for q in item.evidence if quote_in_answer(q, answer)]
        dropped_evidence += len(item.evidence) - len(evidence)
        score = item.score
        status = "assessed"
        if score > UNEVIDENCED_SCORE_CAP and not evidence:
            score = UNEVIDENCED_SCORE_CAP
            status = "capped_no_evidence"
        if has_major_claim and dim.id == rubric.correctness_dimension and score > MAJOR_CLAIM_CAP:
            score = MAJOR_CLAIM_CAP
            status = "capped_incorrect_claim"
        if status != "assessed":
            warnings.append(f"score_capped:{dim.id}")
        dimension_scores.append(
            {
                "dimension": dim.id,
                "label": dim.label,
                "weight": dim.weight,
                "score": score,
                "status": status,
                "rationale": item.rationale.strip(),
                "evidence": evidence[:3],
            }
        )
        weighted += dim.weight * score
        weight_total += dim.weight

    assessed = [d for d in dimension_scores if d["score"] is not None]
    if len(assessed) < MIN_ASSESSED_SHARE * len(rubric.dimensions):
        raise EvaluationOutputError("too_few_dimensions_scored")
    if len(assessed) < len(rubric.dimensions):
        warnings.append(f"dimensions_not_assessed:{len(rubric.dimensions) - len(assessed)}")
        confidence = _lower_confidence(confidence, "medium")
    if dropped_evidence:
        warnings.append(f"unverified_evidence_dropped:{dropped_evidence}")
        confidence = _lower_confidence(confidence, "medium")
    if not any(d["evidence"] for d in assessed):
        confidence = "low"

    overall = round(weighted / weight_total / MAX_SCORE * 100)

    # Expected concepts are checked deterministically too: a concept named in the answer is
    # covered even if the model said otherwise; one never named stays missing unless the
    # model saw an equivalent (a valid alternative), which it reports as covered.
    covered = list(judgement.concepts_covered)
    missing = [m for m in judgement.missing_concepts if not concept_in_answer(m, answer)]
    for concept in ctx.expected_concepts:
        if concept_in_answer(concept, answer):
            covered.append(concept)
        elif not any(normalize(concept) == normalize(c) for c in covered):
            missing.append(concept)

    result = base_result(rubric, "rubric_llm")
    result.update(
        overall_score=overall,
        band=_band(overall),
        dimension_scores=dimension_scores,
        strengths=_dedupe(judgement.strengths, 5),
        weaknesses=_dedupe(judgement.weaknesses, 5),
        concepts_covered=_dedupe(covered, 12),
        missing_concepts=_dedupe(missing, 12),
        incorrect_claims=claims,
        deduction_rationale=judgement.deduction_rationale.strip(),
        improved_answer_example=judgement.improved_answer_example.strip() or None,
        confidence=confidence,
        warnings=warnings,
        notice=(
            "AI assessment against the "
            f"{rubric.id} rubric. Scores are tied to quotes from your answer; treat them as "
            "practice feedback, not a hiring decision."
        ),
    )
    return result
