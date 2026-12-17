"""v2 question bank API: shared approved bank plus the owner's own (generated/authored)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.config import load_settings
from app.llm.router import get_llm_router
from app.questions.metadata import INTERVIEW_TYPE_MAP
from app.questions.models import (
    GenerateQuestionsRequest,
    GenerateQuestionsResponse,
    LifecycleUpdate,
    QuestionCreate,
    QuestionListResponse,
    QuestionTypeLiteral,
    QuestionView,
)
from app.questions.repository import QuestionRepository
from app.questions.service import QuestionError, QuestionService, view
from app.rate_limit import question_generation_limiter
from app.security import get_current_owner

router = APIRouter(prefix="/questions", tags=["Question bank (v2)"])


def get_question_repo() -> QuestionRepository:
    return QuestionRepository()


def get_question_llm_factory():
    """Overridable in tests; the router is built only when generation is requested."""
    return get_llm_router


def _http(exc: QuestionError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
    )


@router.get("", response_model=QuestionListResponse, summary="List questions I can use")
def list_questions(
    question_type: QuestionTypeLiteral | None = None,
    interview_type: Literal["behavioral", "technical", "system_design", "leadership", "mixed"]
    | None = None,
    difficulty: Literal["junior", "mid", "senior", "staff"] | None = None,
    provenance: Literal["approved_bank", "generated", "user_entered"] | None = None,
    lifecycle: Literal["draft", "approved", "retired"] | None = Query(
        default=None, description="Default: draft and approved"
    ),
    job_context_id: str | None = Query(default=None, max_length=64),
    search: str | None = Query(default=None, max_length=100),
    mine_only: bool = False,
    owner_id: str = Depends(get_current_owner),
    repo: QuestionRepository = Depends(get_question_repo),
) -> QuestionListResponse:
    types = (question_type,) if question_type else None
    if interview_type and not types:
        types = INTERVIEW_TYPE_MAP[interview_type]
    rows = repo.list(
        owner_id,
        question_types=types,
        difficulty=difficulty,
        lifecycles=(lifecycle,) if lifecycle else ("draft", "approved"),
        provenance=provenance,
        job_context_id=job_context_id,
        search=search.strip() if search else None,
        include_shared=not mine_only,
    )
    return QuestionListResponse(questions=[view(r) for r in rows], total=len(rows))


@router.post("", response_model=QuestionView, status_code=201, summary="Add my own question")
def create_question(
    payload: QuestionCreate,
    owner_id: str = Depends(get_current_owner),
    repo: QuestionRepository = Depends(get_question_repo),
) -> QuestionView:
    try:
        return QuestionService(repo, lambda: None).create(owner_id, payload)
    except QuestionError as exc:
        raise _http(exc) from exc


@router.post(
    "/generate",
    response_model=GenerateQuestionsResponse,
    summary="Generate grounded questions from a job context and resume",
)
async def generate_questions(
    payload: GenerateQuestionsRequest,
    owner_id: str = Depends(get_current_owner),
    repo: QuestionRepository = Depends(get_question_repo),
    factory=Depends(get_question_llm_factory),
) -> GenerateQuestionsResponse:
    cfg = load_settings()
    allowed, retry_after = question_generation_limiter.hit(
        f"qgen:{owner_id}", cfg.question_generations_per_hour, 3600
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "too_many_generations",
                "message": "Too many generation requests. Try again later.",
            },
            headers={"Retry-After": str(retry_after)},
        )
    try:
        return await run_in_threadpool(QuestionService(repo, factory).generate, owner_id, payload)
    except QuestionError as exc:
        raise _http(exc) from exc


@router.get("/{question_id}", response_model=QuestionView, summary="Get one question")
def get_question(
    question_id: str,
    owner_id: str = Depends(get_current_owner),
    repo: QuestionRepository = Depends(get_question_repo),
) -> QuestionView:
    row = repo.get(owner_id, question_id)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "question_not_found", "message": "Question not found."},
        )
    return view(row)


@router.patch(
    "/{question_id}", response_model=QuestionView, summary="Approve, return to draft or retire"
)
def update_lifecycle(
    question_id: str,
    payload: LifecycleUpdate,
    owner_id: str = Depends(get_current_owner),
    repo: QuestionRepository = Depends(get_question_repo),
) -> QuestionView:
    try:
        return QuestionService(repo, lambda: None).set_lifecycle(
            owner_id, question_id, payload.lifecycle
        )
    except QuestionError as exc:
        raise _http(exc) from exc
