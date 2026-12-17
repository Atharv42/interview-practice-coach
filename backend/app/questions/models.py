"""API schemas for the v2 question bank."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

QuestionTypeLiteral = Literal["behavioral", "technical", "system_design", "leadership", "hr"]
InterviewTypeLiteral = Literal["behavioral", "technical", "system_design", "leadership", "mixed"]
DifficultyLiteral = Literal["junior", "mid", "senior", "staff"]


class GroundingRef(BaseModel):
    source: str
    kind: str
    value: str


class QuestionView(BaseModel):
    question_id: str
    text: str
    question_type: str
    category_label: str | None = None
    difficulty: str | None = None
    role_tags: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    competencies: list[str] = Field(default_factory=list)
    expected_concepts: list[str] = Field(default_factory=list)
    grounding: list[GroundingRef] = Field(default_factory=list)
    rubric_ref: str | None = None
    context_hint: str = ""
    target_duration_seconds: int = 120
    provenance: str
    lifecycle: str
    shared: bool = Field(..., description="True for the shared approved bank (read-only)")
    source_job_context_id: str | None = None
    source_resume_id: str | None = None
    generation_model: str | None = None
    created_at: str


class QuestionListResponse(BaseModel):
    questions: list[QuestionView]
    total: int


class GenerateQuestionsRequest(BaseModel):
    job_context_id: str | None = Field(default=None, max_length=64)
    resume_id: str | None = Field(default=None, max_length=64)
    role_title: str | None = Field(default=None, min_length=2, max_length=120)
    interview_type: InterviewTypeLiteral = "mixed"
    difficulty: DifficultyLiteral | None = None
    count: int = Field(default=5, ge=1, le=10)


class RejectedDraft(BaseModel):
    text: str
    reason: str


class GenerateQuestionsResponse(BaseModel):
    method: Literal["ai", "fallback"]
    questions: list[QuestionView]
    rejected: list[RejectedDraft] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class QuestionCreate(BaseModel):
    text: str = Field(..., min_length=10, max_length=600)
    question_type: QuestionTypeLiteral
    difficulty: DifficultyLiteral | None = None
    skills: list[str] = Field(default_factory=list, max_length=12)
    expected_concepts: list[str] = Field(default_factory=list, max_length=12)
    context_hint: str = Field(default="", max_length=600)
    job_context_id: str | None = Field(default=None, max_length=64)


class LifecycleUpdate(BaseModel):
    lifecycle: Literal["draft", "approved", "retired"]
