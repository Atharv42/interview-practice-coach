"""API schemas for the v2 interview domain."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.audio import AudioMetrics
from app.presentation.models import PresentationAssessment

InterviewStatus = Literal["draft", "active", "completed", "abandoned"]
TurnStatus = Literal["asked", "answered", "skipped"]
TurnKind = Literal["question", "follow_up", "clarification"]
DecisionAction = Literal["start", "next_question", "follow_up", "clarify", "end"]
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
    adaptive: bool = Field(
        default=True,
        description="Adaptive follow-ups, clarifications and difficulty; false = fixed order.",
    )
    max_follow_ups_per_question: int = Field(default=1, ge=0, le=2)
    time_budget_minutes: int | None = Field(
        default=None,
        ge=0,
        le=120,
        description="Interview time budget. Omit for a default from the plan; 0 = no limit.",
    )


class TransitionRequest(BaseModel):
    """Optional optimistic-lock guard for state transitions."""

    expected_version: int | None = Field(default=None, ge=0)


class SubmitAnswerRequest(BaseModel):
    answer_text: str = Field(..., min_length=1, max_length=8000)
    expected_version: int | None = Field(default=None, ge=0)
    voice_session_id: str | None = Field(
        default=None,
        max_length=64,
        description="Recording returned by POST .../voice; answer_text is its (corrected) "
        "transcript",
    )


class AnswerView(BaseModel):
    answer_id: str
    input_mode: str
    answer_text: str
    word_count: int
    created_at: str
    voice_session_id: str | None = None
    transcript_edited: bool = False
    communication: AudioMetrics | None = Field(
        default=None,
        description="Delivery observations for voice answers; never part of semantic scores",
    )
    presentation: PresentationAssessment | None = Field(
        default=None,
        description=(
            "Professional Presentation & Non-verbal Communication observations for a voice "
            "answer (or not_assessed with a reason); never part of semantic scores"
        ),
    )


class VoiceTranscriptionView(BaseModel):
    """A transcribed voice answer awaiting the candidate's confirmation."""

    voice_session_id: str
    transcript: str
    language: str
    duration_seconds: float
    word_count: int
    communication: AudioMetrics
    presentation: PresentationAssessment | None = None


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


class ClarificationView(BaseModel):
    """A clarification the candidate asked for on an open question."""

    request_text: str | None = None
    response_text: str
    created_at: str


class DecisionView(BaseModel):
    """One logged orchestrator (or candidate) decision with its reason and input signals."""

    decision_id: str
    sequence: int
    actor: Literal["orchestrator", "candidate"]
    action: DecisionAction
    reason_code: str
    reason: str
    from_turn_id: str | None = None
    to_turn_id: str | None = None
    signals: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class CoverageItem(BaseModel):
    """Coverage of one planned question type. Unassessed is not the same as weak."""

    category: str
    competencies: list[str] = Field(default_factory=list)
    planned: int
    asked: int
    answered: int
    assessed: int
    follow_ups: int
    average_score: int | None = None


class OrchestrationView(BaseModel):
    adaptive: bool
    max_follow_ups_per_question: int
    follow_ups_used: int
    time_budget_seconds: int | None = None
    elapsed_seconds: int | None = None
    time_left_seconds: int | None = None
    target_difficulty: str | None = None
    difficulty_bounds: list[str] | None = None
    plan_cursor: int


class ClarifyRequest(BaseModel):
    message: str | None = Field(default=None, max_length=500)
    expected_version: int | None = Field(default=None, ge=0)


class DecisionListResponse(BaseModel):
    decisions: list[DecisionView] = Field(default_factory=list)


class TurnView(BaseModel):
    turn_id: str
    turn_index: int
    status: TurnStatus
    turn_kind: TurnKind = "question"
    parent_turn_id: str | None = None
    plan_index: int | None = None
    clarifications: list[ClarificationView] = Field(default_factory=list)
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
    orchestration: OrchestrationView | None = None
    coverage: list[CoverageItem] = Field(default_factory=list)
    last_decision: DecisionView | None = None


class InterviewListResponse(BaseModel):
    interviews: list[InterviewSummary] = Field(default_factory=list)
    total: int = Field(..., ge=0)


class SubmitAnswerResponse(BaseModel):
    """Result of an answer submission. ``replayed`` is true for an idempotent retry."""

    replayed: bool
    interview_version: int
    turn: TurnView
