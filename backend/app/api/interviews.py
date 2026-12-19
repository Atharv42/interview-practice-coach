"""v2 interview API: setup, start, answer (idempotent), skip, clarify, next (orchestrated),
end, decision log, evaluations."""

from __future__ import annotations

import os

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.config import load_settings
from app.interview.jobs import EvaluationJobRunner
from app.interview.models import (
    ClarifyRequest,
    CreateInterviewRequest,
    DecisionListResponse,
    EvaluationView,
    InterviewDetail,
    InterviewListResponse,
    SubmitAnswerRequest,
    SubmitAnswerResponse,
    TransitionRequest,
    VoiceTranscriptionView,
)
from app.interview.repository import InterviewRepository
from app.interview.service import InterviewError, InterviewService, summary
from app.interview.voice import transcribe_voice_answer
from app.pipeline.audio_validator import save_and_validate_upload
from app.pipeline.transcription_provider import TranscriptionProvider
from app.presentation.consent import parse_submission
from app.security import get_current_owner

router = APIRouter(prefix="/interviews", tags=["Interviews (v2)"])


def get_interview_repo() -> InterviewRepository:
    """Dependency provider (overridable in tests)."""
    return InterviewRepository()


def get_voice_transcriber() -> TranscriptionProvider | None:
    """Transcription provider for voice answers; None resolves the configured one per call."""
    return None


def _service(repo: InterviewRepository) -> InterviewService:
    return InterviewService(repo)


def _http(exc: InterviewError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
    )


def _kick(background: BackgroundTasks, repo: InterviewRepository, job_id: str | None) -> None:
    """Run the new evaluation job right after the response instead of waiting for the poller."""
    if job_id and load_settings().evaluation_kick_inline:
        background.add_task(EvaluationJobRunner(repo.db).run_job, job_id)


@router.post("", response_model=InterviewDetail, status_code=201, summary="Set up an interview")
def create_interview(
    payload: CreateInterviewRequest,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).create(owner_id, payload)
    except InterviewError as exc:
        raise _http(exc) from exc


@router.get("", response_model=InterviewListResponse, summary="List my interviews")
def list_interviews(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewListResponse:
    rows, total = repo.list_interviews(owner_id, limit=limit, offset=offset)
    return InterviewListResponse(interviews=[summary(r) for r in rows], total=total)


@router.get("/{interview_id}", response_model=InterviewDetail, summary="Interview detail")
def get_interview(
    interview_id: str,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).detail(owner_id, interview_id)
    except InterviewError as exc:
        raise _http(exc) from exc


@router.delete("/{interview_id}", status_code=204, summary="Delete an interview and its data")
def delete_interview(
    interview_id: str,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> Response:
    if not repo.delete_interview(owner_id, interview_id):
        raise HTTPException(
            status_code=404,
            detail={"code": "interview_not_found", "message": "Interview not found."},
        )
    return Response(status_code=204)


@router.post("/{interview_id}/start", response_model=InterviewDetail, summary="Start")
def start_interview(
    interview_id: str,
    payload: TransitionRequest | None = None,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).start(
            owner_id, interview_id, payload.expected_version if payload else None
        )
    except InterviewError as exc:
        raise _http(exc) from exc


@router.post(
    "/{interview_id}/turns/{turn_id}/answer",
    response_model=SubmitAnswerResponse,
    summary="Submit a text answer (requires Idempotency-Key header)",
)
def submit_answer(
    interview_id: str,
    turn_id: str,
    payload: SubmitAnswerRequest,
    background: BackgroundTasks,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> SubmitAnswerResponse:
    try:
        replayed, job_id, detail = _service(repo).submit_answer(
            owner_id,
            interview_id,
            turn_id,
            payload.answer_text,
            idempotency_key,
            payload.expected_version,
            voice_session_id=payload.voice_session_id,
        )
    except InterviewError as exc:
        raise _http(exc) from exc
    _kick(background, repo, job_id)
    response.status_code = 200 if replayed else 201
    turn = next(t for t in detail.turns if t.turn_id == turn_id)
    return SubmitAnswerResponse(replayed=replayed, interview_version=detail.version, turn=turn)


@router.post(
    "/{interview_id}/turns/{turn_id}/voice",
    response_model=VoiceTranscriptionView,
    status_code=201,
    summary="Transcribe a recorded voice answer (turn-based) for the candidate to confirm",
    description=(
        "Upload one recorded answer (.webm, .ogg, .wav, .mp3, .m4a, .flac). It is transcribed "
        "with the configured speech-to-text provider and kept as a pending take; submit the "
        "(optionally corrected) transcript with `voice_session_id` to the answer endpoint. "
        "422 `no_speech` when nothing was said (nothing stored), 503 "
        "`transcription_unavailable`, 413 `answer_too_long`."
    ),
)
async def transcribe_voice(
    interview_id: str,
    turn_id: str,
    file: UploadFile = File(..., description="Recorded answer"),
    language: str | None = Form(default="en", max_length=8),
    presentation: str | None = Form(
        default=None,
        max_length=400_000,
        description="Optional JSON PresentationSubmission (consent_id + windows)",
    ),
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
    transcriber: TranscriptionProvider | None = Depends(get_voice_transcriber),
) -> VoiceTranscriptionView:
    settings = load_settings()
    try:
        submission = parse_submission(presentation)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_presentation",
                "message": "Presentation observations were malformed.",
            },
        ) from exc
    temp_path: str | None = None
    try:
        temp_path, _ = await save_and_validate_upload(
            file, settings.upload_temp_dir, max_bytes=settings.max_upload_size_bytes
        )
        return await run_in_threadpool(
            transcribe_voice_answer,
            repo,
            owner_id,
            interview_id,
            turn_id,
            temp_path,
            language or None,
            transcriber,
            submission,
        )
    except InterviewError as exc:
        raise _http(exc) from exc
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


@router.post("/{interview_id}/turns/{turn_id}/skip", response_model=InterviewDetail)
def skip_turn(
    interview_id: str,
    turn_id: str,
    payload: TransitionRequest | None = None,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).skip(
            owner_id, interview_id, turn_id, payload.expected_version if payload else None
        )
    except InterviewError as exc:
        raise _http(exc) from exc


@router.post(
    "/{interview_id}/turns/{turn_id}/clarify",
    response_model=InterviewDetail,
    summary="Ask the interviewer to clarify the open question",
)
def clarify_turn(
    interview_id: str,
    turn_id: str,
    payload: ClarifyRequest | None = None,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).request_clarification(
            owner_id,
            interview_id,
            turn_id,
            payload.message if payload else None,
            payload.expected_version if payload else None,
        )
    except InterviewError as exc:
        raise _http(exc) from exc


@router.get(
    "/{interview_id}/decisions",
    response_model=DecisionListResponse,
    summary="Orchestrator decision log with reasons",
)
def list_decisions(
    interview_id: str,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> DecisionListResponse:
    try:
        return DecisionListResponse(decisions=_service(repo).decisions(owner_id, interview_id))
    except InterviewError as exc:
        raise _http(exc) from exc


@router.post(
    "/{interview_id}/next",
    response_model=InterviewDetail,
    summary="Let the orchestrator pick the next step (follow-up, clarify, next question, end)",
)
def next_question(
    interview_id: str,
    payload: TransitionRequest | None = None,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).advance(
            owner_id, interview_id, payload.expected_version if payload else None
        )
    except InterviewError as exc:
        raise _http(exc) from exc


@router.post("/{interview_id}/complete", response_model=InterviewDetail, summary="End early")
def complete_interview(
    interview_id: str,
    payload: TransitionRequest | None = None,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).end(
            owner_id, interview_id, "completed", payload.expected_version if payload else None
        )
    except InterviewError as exc:
        raise _http(exc) from exc


@router.post("/{interview_id}/abandon", response_model=InterviewDetail, summary="Abandon")
def abandon_interview(
    interview_id: str,
    payload: TransitionRequest | None = None,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> InterviewDetail:
    try:
        return _service(repo).end(
            owner_id, interview_id, "abandoned", payload.expected_version if payload else None
        )
    except InterviewError as exc:
        raise _http(exc) from exc


@router.post(
    "/answers/{answer_id}/evaluation/retry",
    response_model=EvaluationView,
    summary="Retry a failed evaluation (idempotent while one is pending)",
)
def retry_evaluation(
    answer_id: str,
    background: BackgroundTasks,
    owner_id: str = Depends(get_current_owner),
    repo: InterviewRepository = Depends(get_interview_repo),
) -> EvaluationView:
    try:
        job_id, view = _service(repo).retry_evaluation(owner_id, answer_id)
    except InterviewError as exc:
        raise _http(exc) from exc
    _kick(background, repo, job_id)
    return view
