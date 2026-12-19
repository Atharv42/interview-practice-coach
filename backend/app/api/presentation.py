"""Presentation analysis consent API (WP9).

Consent is versioned and recorded per Practice Studio recording or per interview. The browser
only starts the camera analyser after a consent has been granted here, and the server only
aggregates and keeps observations that name an active consent (see ``resolve_presentation``).
"""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.sessions import get_session_repo
from app.presentation.consent import (
    POLICY,
    ConsentError,
    ConsentRepository,
    resolve_presentation,
)
from app.presentation.models import (
    ConsentCreateRequest,
    ConsentView,
    ConsentWithdrawResponse,
    PolicyView,
    PresentationAssessment,
    PresentationSubmission,
)
from app.security import get_current_owner
from app.storage.session_repository import SessionRepository

router = APIRouter(prefix="/presentation", tags=["Presentation (WP9)"])


def get_consent_repo() -> ConsentRepository:
    return ConsentRepository()


def _http(exc: ConsentError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


@router.get("/policy", response_model=PolicyView, summary="Current presentation consent text")
def get_policy() -> PolicyView:
    return POLICY


@router.post(
    "/consents",
    response_model=ConsentView,
    status_code=status.HTTP_201_CREATED,
    summary="Record consent to camera-based presentation analysis",
)
def grant_consent(
    payload: ConsentCreateRequest,
    owner_id: str = Depends(get_current_owner),
    repo: ConsentRepository = Depends(get_consent_repo),
) -> ConsentView:
    try:
        return repo.create(owner_id, payload.context, payload.policy_version, payload.interview_id)
    except ConsentError as exc:
        raise _http(exc) from exc


@router.get("/consents", response_model=list[ConsentView], summary="Your consent records")
def list_consents(
    owner_id: str = Depends(get_current_owner),
    repo: ConsentRepository = Depends(get_consent_repo),
) -> list[ConsentView]:
    return repo.list(owner_id)


@router.delete(
    "/consents/{consent_id}",
    response_model=ConsentWithdrawResponse,
    summary="Withdraw consent (and optionally erase the summaries saved under it)",
)
def withdraw_consent(
    consent_id: str,
    erase: bool = Query(default=False, description="Also clear stored presentation summaries"),
    owner_id: str = Depends(get_current_owner),
    repo: ConsentRepository = Depends(get_consent_repo),
) -> ConsentWithdrawResponse:
    try:
        consent, erased = repo.withdraw(owner_id, consent_id, erase)
    except ConsentError as exc:
        raise _http(exc) from exc
    return ConsentWithdrawResponse(consent=consent, erased_records=erased)


@router.post(
    "/sessions/{session_id}",
    response_model=PresentationAssessment,
    status_code=status.HTTP_201_CREATED,
    summary="Attach consented observations to a saved Practice Studio recording",
    description=(
        "Used after a Practice Studio recording is saved (by upload or by the live stream). "
        "The windows are consent-checked and aggregated; only the summary is stored. A "
        "recording's summary can be set once. Interview answers send theirs with the voice "
        "upload instead."
    ),
)
def attach_to_session(
    session_id: str,
    payload: PresentationSubmission,
    owner_id: str = Depends(get_current_owner),
    sessions: SessionRepository = Depends(get_session_repo),
) -> PresentationAssessment:
    detail = sessions.get_session(session_id, owner_id=owner_id)
    if detail is None or session_id.startswith("voice_"):
        raise HTTPException(
            status_code=404,
            detail={"code": "session_not_found", "message": "Recording not found."},
        )
    assessment = resolve_presentation(sessions.db, owner_id, payload, "practice")
    if assessment is None or not sessions.attach_presentation(session_id, owner_id, assessment):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "presentation_already_recorded",
                "message": "This recording already has presentation observations.",
            },
        )
    return assessment
