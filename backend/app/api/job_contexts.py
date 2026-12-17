"""v2 job context API: target role (mandatory), optional company and job description."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response

from app.config import load_settings
from app.jobctx.models import (
    JobContextCreate,
    JobContextListResponse,
    JobContextUpdate,
    JobContextView,
    ParsedJobDescription,
)
from app.jobctx.parser import parse_job_description
from app.jobctx.repository import JobContextRepository
from app.security import get_current_owner

router = APIRouter(prefix="/job-contexts", tags=["Job context (v2)"])


def get_job_context_repo() -> JobContextRepository:
    return JobContextRepository()


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"code": "job_context_not_found", "message": "Job context not found."},
    )


def _clean(values: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in values.items():
        if isinstance(value, str):
            value = value.strip() or None
        cleaned[key] = value
    jd = cleaned.get("jd_text")
    max_chars = load_settings().jd_max_chars
    if jd and len(jd) > max_chars:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "jd_too_long",
                "message": f"The job description is limited to {max_chars} characters.",
            },
        )
    return cleaned


def view(row: dict[str, Any]) -> JobContextView:
    import json

    parsed = ParsedJobDescription.model_validate(json.loads(row.get("parsed_json") or "{}"))
    return JobContextView(
        job_context_id=row["job_context_id"],
        role_title=row["role_title"],
        company_name=row.get("company_name"),
        seniority=row.get("seniority"),
        effective_seniority=row.get("seniority") or parsed.seniority_hint,
        jd_text=row.get("jd_text"),
        company_notes=row.get("company_notes"),
        parsed=parsed,
        parse_method=row["parse_method"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.post("", response_model=JobContextView, status_code=201, summary="Create a job context")
def create_job_context(
    payload: JobContextCreate,
    owner_id: str = Depends(get_current_owner),
    repo: JobContextRepository = Depends(get_job_context_repo),
) -> JobContextView:
    values = _clean(payload.model_dump())
    if not values.get("role_title") or len(values["role_title"]) < 2:
        raise HTTPException(
            status_code=422, detail={"code": "role_required", "message": "Role is required."}
        )
    parsed = parse_job_description(
        values.get("jd_text"), values["role_title"], values.get("company_notes")
    )
    job_context_id = repo.create(owner_id, values, parsed)
    row = repo.get(owner_id, job_context_id)
    assert row is not None
    return view(row)


@router.get("", response_model=JobContextListResponse, summary="List my job contexts")
def list_job_contexts(
    owner_id: str = Depends(get_current_owner),
    repo: JobContextRepository = Depends(get_job_context_repo),
) -> JobContextListResponse:
    rows = repo.list(owner_id)
    return JobContextListResponse(job_contexts=[view(r) for r in rows], total=len(rows))


@router.get("/{job_context_id}", response_model=JobContextView)
def get_job_context(
    job_context_id: str,
    owner_id: str = Depends(get_current_owner),
    repo: JobContextRepository = Depends(get_job_context_repo),
) -> JobContextView:
    row = repo.get(owner_id, job_context_id)
    if row is None:
        raise _not_found()
    return view(row)


@router.patch("/{job_context_id}", response_model=JobContextView, summary="Edit (re-parses JD)")
def update_job_context(
    job_context_id: str,
    payload: JobContextUpdate,
    owner_id: str = Depends(get_current_owner),
    repo: JobContextRepository = Depends(get_job_context_repo),
) -> JobContextView:
    row = repo.get(owner_id, job_context_id)
    if row is None:
        raise _not_found()
    values = _clean(payload.model_dump(exclude_unset=True))
    if "role_title" in values and not values["role_title"]:
        raise HTTPException(
            status_code=422, detail={"code": "role_required", "message": "Role is required."}
        )
    merged = {**row, **values}
    parsed = parse_job_description(
        merged.get("jd_text"), merged["role_title"], merged.get("company_notes")
    )
    repo.update(owner_id, job_context_id, values, parsed)
    updated = repo.get(owner_id, job_context_id)
    assert updated is not None
    return view(updated)


@router.delete("/{job_context_id}", status_code=204)
def delete_job_context(
    job_context_id: str,
    owner_id: str = Depends(get_current_owner),
    repo: JobContextRepository = Depends(get_job_context_repo),
) -> Response:
    if not repo.delete(owner_id, job_context_id):
        raise _not_found()
    return Response(status_code=204)
