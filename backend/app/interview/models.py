"""API schemas for the v2 interview domain."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

InterviewStatus = Literal["draft", "active", "completed", "abandoned"]
TurnStatus = Literal["asked", "answered", "skipped"]
EvaluationStatus = Literal["pending", "running", "completed", "failed"]
InterviewType = Literal["behavioral", "technical", "system_design", "leadership", "mixed"]
Difficulty = Literal["junior", "mid", "senior", "staff"]


class CreateInterviewRequest(BaseModel):
    """Set up a text-mode interview.

    A role is mandatory: give ``role_title`` or a ``job_context_id`` whose role is used.
    """

    role_title: str | None = Field(default=None, min_length=2, max_length=120)
    job_context_id: str | None = Field(default=None, max_length=64)
    resume_id: str | None = Field(default=None, max_length=64)
    interview_type: InterviewType = "mixed"
    difficulty: Difficulty | None = None
    question_count: int = Field(default=5, ge=1, le=10)
    question_ids: list[str] | None = Field(
        default=None,
        max_length=10,
        description="Explicit questions to ask, in order (bank or your own, not retired).",
    )
    mode: Literal["text"] = "text"


class TransitionRequest(BaseModel):
    """Optional optimistic-lock guard for state transitions."""

    expected_version: int | None = Field(default=None, ge=0)


class SubmitAnswerRequest(BaseModel):
    answer_text: str = Field(..., min_length=1, max_length=8000)
    expected_version: int | None = Field(default=None, ge=0)


class AnswerView(BaseModel):
    answer_id: str
    input_mode: str
    answer_text: str
    word_count: int
    created_at: str


class EvaluationView(BaseModel):
    evaluation_id: str
    answer_id: str
    version: int
    status: EvaluationStatus
    evaluator: str | None = None
    rubric_version: str | None = None
    provider: str | None = None
    model: str | None = None
    result: dict[str, Any] | None = None
    error_code: str | None = None
    created_at: str
    updated_at: str


class TurnView(BaseModel):
    turn_id: str
    turn_index: int
    status: TurnStatus
    question_id: str | None = None
    question_text: str
    question_category: str | None = None
    difficulty: str | None = None
    provenance: str
    asked_at: str
    answered_at: str | None = None
    answer: AnswerView | None = None
    evaluation: EvaluationView | None = None


class InterviewSummary(BaseModel):
    interview_id: str
    status: InterviewStatus
    mode: str
    role_title: str
    interview_type: str
    difficulty: str | None = None
    planned_question_count: int
    current_turn_index: int
    version: int
    job_context_id: str | None = None
    resume_id: str | None = None
    created_at: str
    updated_at: str
    started_at: str | None = None
    ended_at: str | None = None


class InterviewDetail(InterviewSummary):
    turns: list[TurnView] = Field(default_factory=list)
    current_turn: TurnView | None = None
    answered_count: int = 0
    pending_evaluations: int = 0


class InterviewListResponse(BaseModel):
    interviews: list[InterviewSummary] = Field(default_factory=list)
    total: int = Field(..., ge=0)


class SubmitAnswerResponse(BaseModel):
    """Result of an answer submission. ``replayed`` is true for an idempotent retry."""

    replayed: bool
    interview_version: int
    turn: TurnView
