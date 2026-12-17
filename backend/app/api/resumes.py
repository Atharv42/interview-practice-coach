"""v2 resume API: upload, review, correct, re-extract, delete."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from starlette.concurrency import run_in_threadpool

from app.config import load_settings
from app.llm.router import get_llm_router
from app.rate_limit import resume_upload_limiter
from app.resume.models import CorrectionRequest, ResumeDetail, ResumeListResponse
from app.resume.repository import ResumeRepository
from app.resume.service import ResumeError, ResumeService, summary
from app.security import get_current_owner

router = APIRouter(prefix="/resumes", tags=["Resumes (v2)"])


def get_resume_repo() -> ResumeRepository:
    return ResumeRepository()


def get_llm_router_factory():
    """Overridable in tests; the router is built only when AI structuring is requested."""
    return get_llm_router


def _service(repo: ResumeRepository, factory) -> ResumeService:
    return ResumeService(repo, router_factory=factory)


def _http(exc: ResumeError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
    )


@router.post("", response_model=ResumeDetail, status_code=201, summary="Upload a resume")
async def upload_resume(
    response: Response,
    file: UploadFile = File(..., description="PDF, DOCX or TXT resume"),
    use_ai: bool = Query(default=False, description="Also structure with the configured LLM"),
    owner_id: str = Depends(get_current_owner),
    repo: ResumeRepository = Depends(get_resume_repo),
    factory=Depends(get_llm_router_factory),
) -> ResumeDetail:
    cfg = load_settings()
    allowed, retry_after = resume_upload_limiter.hit(
        f"resume:{owner_id}", cfg.resume_uploads_per_hour, 3600
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail={"code": "too_many_uploads", "message": "Too many uploads. Try again later."},
            headers={"Retry-After": str(retry_after)},
        )
    max_bytes = cfg.resume_max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)  # never buffer more than the cap
    await file.close()
    try:
        detail = await run_in_threadpool(
            _service(repo, factory).upload,
            owner_id,
            file.filename or "",
            file.content_type,
            data,
            use_ai=use_ai,
            cfg=cfg,
        )
    except ResumeError as exc:
        raise _http(exc) from exc
    if detail.reused:
        response.status_code = 200
    return detail


@router.get("", response_model=ResumeListResponse, summary="List my resumes")
def list_resumes(
    owner_id: str = Depends(get_current_owner),
    repo: ResumeRepository = Depends(get_resume_repo),
) -> ResumeListResponse:
    rows = repo.list(owner_id)
    return ResumeListResponse(resumes=[summary(r) for r in rows], total=len(rows))


@router.get("/{resume_id}", response_model=ResumeDetail, summary="Review extracted fields")
def get_resume(
    resume_id: str,
    include_text: bool = Query(default=False),
    owner_id: str = Depends(get_current_owner),
    repo: ResumeRepository = Depends(get_resume_repo),
) -> ResumeDetail:
    try:
        return _service(repo, None).detail(owner_id, resume_id, include_text=include_text)
    except ResumeError as exc:
        raise _http(exc) from exc


@router.patch("/{resume_id}/fields", response_model=ResumeDetail, summary="Correct fields")
def correct_resume(
    resume_id: str,
    payload: CorrectionRequest,
    owner_id: str = Depends(get_current_owner),
    repo: ResumeRepository = Depends(get_resume_repo),
) -> ResumeDetail:
    try:
        return _service(repo, None).correct(owner_id, resume_id, payload)
    except ResumeError as exc:
        raise _http(exc) from exc


@router.post(
    "/{resume_id}/reparse",
    response_model=ResumeDetail,
    summary="Re-extract (keeps every field the candidate edited, verified or removed)",
)
def reparse_resume(
    resume_id: str,
    use_ai: bool = Query(default=False),
    owner_id: str = Depends(get_current_owner),
    repo: ResumeRepository = Depends(get_resume_repo),
    factory=Depends(get_llm_router_factory),
) -> ResumeDetail:
    try:
        return _service(repo, factory).reparse(owner_id, resume_id, use_ai)
    except ResumeError as exc:
        raise _http(exc) from exc


@router.delete("/{resume_id}", status_code=204, summary="Delete a resume and its text")
def delete_resume(
    resume_id: str,
    owner_id: str = Depends(get_current_owner),
    repo: ResumeRepository = Depends(get_resume_repo),
) -> Response:
    try:
        _service(repo, None).delete(owner_id, resume_id)
    except ResumeError as exc:
        raise _http(exc) from exc
    return Response(status_code=204)
