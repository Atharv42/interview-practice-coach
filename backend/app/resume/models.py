"""API schemas for resumes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Section = Literal["summary", "skills", "experience", "education", "projects", "certifications"]
Provenance = Literal["extracted", "llm_extracted", "user_entered", "user_verified"]


class ResumeFieldView(BaseModel):
    section: Section
    key: str
    value: dict[str, Any]
    provenance: Provenance
    confidence: float | None = None


class ResumeSummary(BaseModel):
    resume_id: str
    filename: str
    file_type: str
    size_bytes: int
    page_count: int | None = None
    status: str
    parse_method: str
    created_at: str
    updated_at: str


class ResumeDetail(ResumeSummary):
    text_chars: int = 0
    text_truncated: bool = False
    warnings: list[str] = Field(default_factory=list)
    sections: dict[str, list[ResumeFieldView]] = Field(default_factory=dict)
    skills: list[str] = Field(default_factory=list)
    years_experience: float | None = None
    removed_count: int = 0
    extracted_text: str | None = None
    reused: bool = False
    skipped_user_fields: int = 0


class ResumeListResponse(BaseModel):
    resumes: list[ResumeSummary] = Field(default_factory=list)
    total: int = 0


class FieldCorrection(BaseModel):
    """``set`` writes a candidate value, ``verify`` confirms an extracted one, ``remove`` hides it
    and stops re-extraction from bringing it back."""

    section: Section
    key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9+#._\-]{1,80}$")
    action: Literal["set", "verify", "remove"]
    value: dict[str, Any] | None = None


class CorrectionRequest(BaseModel):
    corrections: list[FieldCorrection] = Field(..., min_length=1, max_length=50)
