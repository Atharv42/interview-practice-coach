"""v2 candidate profile API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.jobctx.repository import JobContextRepository
from app.profile.models import ProfileUpdate, ProfileView, SkillSource
from app.profile.repository import ProfileRepository
from app.resume.parser import USER_REMOVED
from app.resume.repository import ResumeRepository
from app.security import get_current_owner
from app.skills import normalize_skill, skill_key

router = APIRouter(prefix="/profile", tags=["Profile (v2)"])


def get_profile_repo() -> ProfileRepository:
    return ProfileRepository()


def _view(repo: ProfileRepository, owner_id: str) -> ProfileView:
    row = repo.get_or_create(owner_id)
    sources: dict[str, SkillSource] = {}
    for name in row["skills"]:
        sources[skill_key(name)] = SkillSource(name=name, declared=True)
    if row.get("default_resume_id"):
        for f in ResumeRepository(repo.db).fields(owner_id, row["default_resume_id"]):
            if f["section"] != "skills" or f["provenance"] == USER_REMOVED:
                continue
            key = f["field_key"]
            entry = sources.setdefault(key, SkillSource(name=f["value"].get("name", key)))
            entry.from_resume = True
            entry.resume_provenance = f["provenance"]
    return ProfileView(
        display_name=row.get("display_name"),
        target_role=row.get("target_role"),
        years_experience=row.get("years_experience"),
        skills=row["skills"],
        default_resume_id=row.get("default_resume_id"),
        default_job_context_id=row.get("default_job_context_id"),
        skill_sources=list(sources.values()),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.get("", response_model=ProfileView, summary="My profile")
def get_profile(
    owner_id: str = Depends(get_current_owner),
    repo: ProfileRepository = Depends(get_profile_repo),
) -> ProfileView:
    return _view(repo, owner_id)


@router.patch("", response_model=ProfileView, summary="Update my profile")
def update_profile(
    payload: ProfileUpdate,
    owner_id: str = Depends(get_current_owner),
    repo: ProfileRepository = Depends(get_profile_repo),
) -> ProfileView:
    values: dict[str, Any] = payload.model_dump(exclude_unset=True)
    for key in ("display_name", "target_role"):
        if isinstance(values.get(key), str):
            values[key] = values[key].strip() or None
    if "skills" in values:
        deduped: dict[str, str] = {}
        for name in values["skills"] or []:
            canonical = normalize_skill(str(name))[:80]
            if canonical:
                deduped.setdefault(skill_key(canonical), canonical)
        values["skills"] = list(deduped.values())
    if values.get("default_resume_id") and not ResumeRepository(repo.db).get(
        owner_id, values["default_resume_id"]
    ):
        raise HTTPException(
            status_code=404, detail={"code": "resume_not_found", "message": "Resume not found."}
        )
    if values.get("default_job_context_id") and not JobContextRepository(repo.db).get(
        owner_id, values["default_job_context_id"]
    ):
        raise HTTPException(
            status_code=404,
            detail={"code": "job_context_not_found", "message": "Job context not found."},
        )
    repo.update(owner_id, values)
    return _view(repo, owner_id)
