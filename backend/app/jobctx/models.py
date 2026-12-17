"""API schemas for job contexts."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Seniority = Literal["junior", "mid", "senior", "staff"]


class JobContextCreate(BaseModel):
    role_title: str = Field(..., min_length=2, max_length=120)
    company_name: str | None = Field(default=None, max_length=120)
    seniority: Seniority | None = None
    jd_text: str | None = Field(default=None, max_length=100_000)
    company_notes: str | None = Field(default=None, max_length=2000)


class JobContextUpdate(BaseModel):
    role_title: str | None = Field(default=None, min_length=2, max_length=120)
    company_name: str | None = Field(default=None, max_length=120)
    seniority: Seniority | None = None
    jd_text: str | None = Field(default=None, max_length=100_000)
    company_notes: str | None = Field(default=None, max_length=2000)


class CompanyFact(BaseModel):
    text: str
    source: Literal["job_description", "user_notes"]
    verified: bool = False


class ParsedJobDescription(BaseModel):
    responsibilities: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)
    preferred: list[str] = Field(default_factory=list)
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    mentioned_skills: list[str] = Field(default_factory=list)
    years_required: int | None = None
    seniority_hint: Seniority | None = None
    company_facts: list[CompanyFact] = Field(default_factory=list)


class JobContextView(BaseModel):
    job_context_id: str
    role_title: str
    company_name: str | None = None
    seniority: Seniority | None = None
    effective_seniority: Seniority | None = None
    jd_text: str | None = None
    company_notes: str | None = None
    parsed: ParsedJobDescription
    parse_method: str
    created_at: str
    updated_at: str


class JobContextListResponse(BaseModel):
    job_contexts: list[JobContextView] = Field(default_factory=list)
    total: int = 0
