"""Shapes for rubric evaluation: what the model must return, and what we store."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Confidence = Literal["low", "medium", "high"]
RESULT_SCHEMA_VERSION = "evaluation-result-v1"


class DimensionJudgement(BaseModel):
    dimension: str = Field(..., max_length=60)
    score: int = Field(..., ge=0, le=4)
    rationale: str = Field(default="", max_length=600)
    evidence: list[str] = Field(default_factory=list, max_length=4)


class IncorrectClaim(BaseModel):
    quote: str = Field(..., max_length=400)
    issue: str = Field(..., max_length=400)
    severity: Literal["major", "minor"] = "minor"


class RubricJudgement(BaseModel):
    """The only JSON the evaluator model may return. Everything else is computed by us."""

    assessable: bool = True
    insufficient_reason: str | None = Field(default=None, max_length=300)
    dimensions: list[DimensionJudgement] = Field(default_factory=list, max_length=8)
    strengths: list[str] = Field(default_factory=list, max_length=5)
    weaknesses: list[str] = Field(default_factory=list, max_length=5)
    concepts_covered: list[str] = Field(default_factory=list, max_length=12)
    missing_concepts: list[str] = Field(default_factory=list, max_length=12)
    incorrect_claims: list[IncorrectClaim] = Field(default_factory=list, max_length=6)
    deduction_rationale: str = Field(default="", max_length=800)
    improved_answer_example: str = Field(default="", max_length=2000)
    confidence: Confidence = "medium"
