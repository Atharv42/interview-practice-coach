"""API schemas for the candidate profile."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ProfileUpdate(BaseModel):
    """Partial update: only fields that are sent are changed; send null to clear one."""

    display_name: str | None = Field(default=None, max_length=120)
    target_role: str | None = Field(default=None, max_length=120)
    years_experience: float | None = Field(default=None, ge=0, le=60)
    skills: list[str] | None = Field(default=None, max_length=100)
    default_resume_id: str | None = Field(default=None, max_length=64)
    default_job_context_id: str | None = Field(default=None, max_length=64)


class SkillSource(BaseModel):
    name: str
    declared: bool = False
    from_resume: bool = False
    resume_provenance: (
        Literal["extracted", "llm_extracted", "user_entered", "user_verified"] | None
    ) = None


class ProfileView(BaseModel):
    display_name: str | None = None
    target_role: str | None = None
    years_experience: float | None = None
    skills: list[str] = Field(default_factory=list)
    default_resume_id: str | None = None
    default_job_context_id: str | None = None
    skill_sources: list[SkillSource] = Field(default_factory=list)
    created_at: str
    updated_at: str
