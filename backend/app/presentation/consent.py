"""Versioned consent records for presentation analysis, and consent-gated aggregation.

A consent covers one context: a Practice Studio recording ("practice") or one interview
("interview", bound to its interview_id). Observations are only aggregated and stored when the
submission names an active consent of the same owner, context and policy version; otherwise the
windows are discarded and the recording is marked ``not_assessed`` with the reason.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from app.presentation.aggregate import aggregate_presentation, not_assessed
from app.presentation.models import (
    ConsentView,
    PolicyView,
    PresentationAssessment,
    PresentationSubmission,
)
from app.storage.database import Database, get_database

POLICY_VERSION = "2026-12-19.v1"
POLICY = PolicyView(
    policy_version=POLICY_VERSION,
    title="Camera-based presentation feedback",
    summary=[
        "Optional and off by default. You can practise without it.",
        "Your camera video is analysed only inside your browser; video is never uploaded "
        "or recorded by this feature.",
        "Only short numeric summaries are sent: head orientation, framing, steadiness and "
        "hand visibility/movement, with how reliable the tracking was.",
        "It does not estimate eye gaze, emotion, confidence, honesty or personality, and it "
        "never changes the content or rubric scores of your answers.",
        "Used only to show you presentation feedback for this practice. Not shared, not used "
        "to train models.",
        "You can withdraw at any time; withdrawing stops analysis and can erase the summaries "
        "already saved.",
    ],
    retention=(
        "Summaries are kept with the recording they describe and are deleted when you delete "
        "that recording or interview, or when you withdraw consent with erase."
    ),
    analyzer="MediaPipe Tasks Vision (face landmarks and pose), running locally in the browser",
)


class ConsentError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _view(row: dict[str, Any]) -> ConsentView:
    return ConsentView(
        consent_id=row["consent_id"],
        context=row["context"],
        interview_id=row.get("interview_id"),
        policy_version=row["policy_version"],
        granted_at=row["granted_at"],
        withdrawn_at=row.get("withdrawn_at"),
        active=row.get("withdrawn_at") is None and row["policy_version"] == POLICY_VERSION,
    )


class ConsentRepository:
    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def create(
        self, owner_id: str, context: str, policy_version: str, interview_id: str | None
    ) -> ConsentView:
        if policy_version != POLICY_VERSION:
            raise ConsentError(
                "policy_version_mismatch",
                "The consent text has changed. Please review the current version.",
            )
        if context == "interview":
            if not interview_id:
                raise ConsentError("interview_required", "interview_id is required.")
            with self.db.connection() as conn:
                found = conn.execute(
                    "SELECT interview_id FROM interviews WHERE interview_id = ? AND owner_id = ?",
                    (interview_id, owner_id),
                ).fetchone()
            if not found:
                raise ConsentError("interview_not_found", "Interview not found.", 404)
        elif interview_id:
            raise ConsentError("unexpected_interview", "Practice consent has no interview.")
        row = {
            "consent_id": f"pc_{uuid.uuid4().hex[:20]}",
            "owner_id": owner_id,
            "context": context,
            "interview_id": interview_id,
            "policy_version": policy_version,
            "granted_at": _now(),
            "withdrawn_at": None,
        }
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO presentation_consents (
                    consent_id, owner_id, context, interview_id, policy_version, granted_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    row["consent_id"],
                    owner_id,
                    context,
                    interview_id,
                    policy_version,
                    row["granted_at"],
                ),
            )
        return _view(row)

    def get(self, owner_id: str, consent_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM presentation_consents WHERE consent_id = ? AND owner_id = ?",
                (consent_id, owner_id),
            ).fetchone()
        return dict(row) if row else None

    def list(self, owner_id: str) -> list[ConsentView]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM presentation_consents WHERE owner_id = ? ORDER BY granted_at DESC",
                (owner_id,),
            ).fetchall()
        return [_view(dict(r)) for r in rows]

    def withdraw(self, owner_id: str, consent_id: str, erase: bool) -> tuple[ConsentView, int]:
        row = self.get(owner_id, consent_id)
        if row is None:
            raise ConsentError("consent_not_found", "Consent not found.", 404)
        if row.get("withdrawn_at") is None:
            row["withdrawn_at"] = _now()
            with self.db.connection() as conn:
                conn.execute(
                    "UPDATE presentation_consents SET withdrawn_at = ? "
                    "WHERE consent_id = ? AND owner_id = ?",
                    (row["withdrawn_at"], consent_id, owner_id),
                )
        erased = self.erase_summaries(owner_id, consent_id) if erase else 0
        return _view(row), erased

    def erase_summaries(self, owner_id: str, consent_id: str) -> int:
        """Clear stored presentation summaries recorded under this consent."""
        erased = 0
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT session_id, presentation_json FROM sessions "
                "WHERE owner_id = ? AND presentation_json LIKE ?",
                (owner_id, f"%{consent_id}%"),
            ).fetchall()
            for r in rows:
                try:
                    data = json.loads(r["presentation_json"] or "{}")
                except ValueError:
                    data = {}
                if data.get("consent_id") != consent_id:
                    continue
                cleared = not_assessed("consent_withdrawn", consent_id=consent_id)
                conn.execute(
                    "UPDATE sessions SET presentation_json = ? "
                    "WHERE session_id = ? AND owner_id = ?",
                    (cleared.model_dump_json(), r["session_id"], owner_id),
                )
                erased += 1
        return erased


def resolve_presentation(
    db: Database,
    owner_id: str,
    submission: PresentationSubmission | None,
    context: str,
    interview_id: str | None = None,
) -> PresentationAssessment | None:
    """Consent-gate a submission and aggregate it. None means the camera feature was off."""
    if submission is None:
        return None
    row = ConsentRepository(db).get(owner_id, submission.consent_id)
    analyzer = submission.analyzer
    if (
        row is None
        or row["context"] != context
        or (context == "interview" and row.get("interview_id") != interview_id)
    ):
        return not_assessed("consent_missing", analyzer=analyzer)
    if row.get("withdrawn_at") is not None:
        return not_assessed("consent_withdrawn", consent_id=row["consent_id"], analyzer=analyzer)
    if row["policy_version"] != POLICY_VERSION:
        return not_assessed("consent_missing", consent_id=row["consent_id"], analyzer=analyzer)
    return aggregate_presentation(submission, policy_version=row["policy_version"])


def parse_submission(raw: str | None) -> PresentationSubmission | None:
    """Parse the multipart ``presentation`` field (JSON) of a voice upload."""
    if raw is None or not raw.strip():
        return None
    return PresentationSubmission.model_validate_json(raw)


def stored_assessment(raw: str | None) -> PresentationAssessment:
    """Read sessions.presentation_json; empty means the feature was off for that recording."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict) or not data:
        return not_assessed("camera_off")
    try:
        return PresentationAssessment.model_validate(data)
    except ValueError:
        return not_assessed("camera_off")
