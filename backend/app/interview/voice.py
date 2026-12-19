"""Voice answers: record -> existing transcription pipeline -> candidate confirms -> orchestrator.

Voice is turn-based (buffered), not real-time conversation: the browser records one answer,
uploads it, and the existing faster-whisper / external transcription provider turns it into
text. The transcript is shown to the candidate, who may correct it, and is then submitted
through the same idempotent answer endpoint as a typed answer, so evaluation and the
orchestrator treat both modes identically. Delivery metrics stay with the recording and never
feed semantic scores.

A recording with no detectable speech is rejected with ``no_speech`` and nothing is stored:
no transcript is ever fabricated.
"""

from __future__ import annotations

import logging
import uuid

from app.config import load_settings
from app.interview.models import VoiceTranscriptionView
from app.interview.repository import InterviewRepository
from app.interview.service import (
    ConflictError,
    InterviewService,
    NotFoundError,
    TooLargeError,
    UnavailableError,
    UnprocessableError,
)
from app.models.session import SessionCreateRequest
from app.pipeline.audio_features import clean_token
from app.pipeline.audio_quality import analyze_audio_quality
from app.pipeline.audio_transcriber import AudioTranscriber
from app.pipeline.communication import measure_recording
from app.pipeline.transcription_provider import (
    TranscriptionProvider,
    TranscriptionUnavailableError,
    resolve_transcription_service,
)
from app.presentation.consent import resolve_presentation, stored_assessment
from app.presentation.models import PresentationSubmission
from app.storage.session_repository import SessionRepository

logger = logging.getLogger(__name__)


def probe_duration(audio_path: str) -> float:
    """Container duration in seconds via PyAV, or 0.0 when unknown."""
    try:
        import av

        with av.open(audio_path) as container:
            if container.duration:
                return round(float(container.duration) / 1_000_000.0, 2)
    except Exception:
        pass
    return 0.0


def _no_speech_message(audio_path: str) -> str:
    quality = analyze_audio_quality(audio_path)
    hint = "Check that the right microphone is selected and not muted"
    if quality is not None and "too_quiet" in quality.warnings:
        hint = "The recording was very quiet: move closer to the microphone or raise its level"
    return (
        f"No speech was detected in the recording. {hint}, then record again or type your "
        "answer. Nothing was saved."
    )


def transcribe_voice_answer(
    repo: InterviewRepository,
    owner_id: str,
    interview_id: str,
    turn_id: str,
    audio_path: str,
    language: str | None = "en",
    transcriber: TranscriptionProvider | None = None,
    presentation: PresentationSubmission | None = None,
) -> VoiceTranscriptionView:
    """Transcribe one recorded answer for an open question and keep it as a pending take."""
    settings = load_settings()
    service = InterviewService(repo)
    interview = service._load(owner_id, interview_id)
    if interview.status != "active":
        raise ConflictError("interview_not_active", "Interview is not active.")
    turn = repo.get_turn(owner_id, interview_id, turn_id)
    if turn is None:
        raise NotFoundError("turn_not_found", "Question not found in this interview.")
    if turn["turn_index"] != interview.current_turn_index or turn["status"] != "asked":
        raise ConflictError("turn_not_open", "This question is no longer open for answers.")

    container_seconds = probe_duration(audio_path)
    if container_seconds > settings.voice_max_answer_seconds:
        raise TooLargeError(
            "answer_too_long",
            f"Recording is {container_seconds:.0f}s; the limit is "
            f"{settings.voice_max_answer_seconds}s per answer.",
        )

    try:
        provider = transcriber or resolve_transcription_service()
        with AudioTranscriber.get_semaphore():
            text, detected_lang, _prob, segments, words = provider.transcribe(
                audio_path, language=language
            )
    except TranscriptionUnavailableError as exc:
        logger.warning("Voice answer transcription unavailable: %s", exc)
        raise UnavailableError(
            "transcription_unavailable",
            "Speech-to-text is not available right now. Type your answer instead, or try "
            "again later. Nothing was saved.",
        ) from exc

    spoken = [w for w in words if clean_token(w.word)]
    transcript = " ".join((text or "").split())
    if not transcript or (words and not spoken):
        raise UnprocessableError("no_speech", _no_speech_message(audio_path))

    speech_end = max((s.end for s in segments), default=0.0) or max(
        (w.end for w in spoken), default=0.0
    )
    total = max(speech_end, container_seconds)
    metrics = measure_recording(words=spoken, total_duration=total, audio_path=audio_path)

    # Camera observations are kept only under an active consent for this interview.
    assessment = resolve_presentation(
        repo.db, owner_id, presentation, "interview", interview_id=interview_id
    )

    # A new take replaces earlier unused takes of the same question.
    repo.delete_unused_voice_takes(owner_id, interview_id, turn_id)
    session_id = f"voice_{uuid.uuid4().hex[:16]}"
    question = " ".join(str(turn.get("question_text") or "").split())
    SessionRepository(db=repo.db).create_session(
        SessionCreateRequest(
            session_id=session_id,
            title=f"Interview answer: {question[:150]}",
            notes=repo.voice_marker(interview_id, turn_id),
            language=detected_lang or language or "en",
            duration_seconds=round(total, 2),
            transcript=transcript,
            audio_metrics=metrics,
            audio_segments=segments,
            audio_words=words,
        ),
        owner_id=owner_id,
        presentation=assessment,
    )
    return VoiceTranscriptionView(
        voice_session_id=session_id,
        transcript=transcript,
        language=detected_lang or language or "en",
        duration_seconds=round(total, 2),
        word_count=len(transcript.split()),
        communication=metrics.model_copy(update={"pauses": []}),
        presentation=assessment or stored_assessment(None),
    )
