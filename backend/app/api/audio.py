"""API endpoints for audio upload, transcription, and delivery metric analysis."""

import logging
import os

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from starlette.concurrency import run_in_threadpool

from app.config import load_settings
from app.models.audio import AudioAnalysisResponse
from app.pipeline.audio_features import DEFAULT_PAUSE_THRESHOLD_SECONDS
from app.pipeline.audio_transcriber import AudioTranscriber
from app.pipeline.audio_validator import save_and_validate_upload
from app.pipeline.communication import measure_recording
from app.pipeline.transcription_provider import (
    TranscriptionProvider,
    TranscriptionUnavailableError,
    resolve_transcription_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/audio", tags=["Audio Pipeline"])


def get_transcriber() -> TranscriptionProvider:
    """Dependency provider for active transcription service (local or external)."""
    try:
        return resolve_transcription_service()
    except TranscriptionUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


def _probe_container_duration(audio_path: str) -> float:
    """Attempt to read container duration in seconds via PyAV."""
    try:
        import av

        with av.open(audio_path) as container:
            if container.duration:
                return round(float(container.duration) / 1000000.0, 2)
    except Exception:
        pass
    return 0.0


def _run_transcription_bounded(
    transcriber: TranscriptionProvider,
    audio_path: str,
    language: str | None,
):
    """Run transcription under concurrency guard to protect container memory/CPU."""
    sem = AudioTranscriber.get_semaphore()
    with sem:
        return transcriber.transcribe(audio_path, language=language)


@router.post(
    "/analyze",
    response_model=AudioAnalysisResponse,
    status_code=status.HTTP_200_OK,
    summary="Transcribe practice audio and extract delivery metrics",
    description=(
        "Upload a supported audio file (.wav, .mp3, .m4a, .ogg, .webm, .flac). "
        "Transcribes speech using faster-whisper or an external Whisper API and computes "
        "objective delivery mechanics including speaking pace (WPM), pauses, and filler words."
    ),
)
async def analyze_audio(
    file: UploadFile = File(..., description="Audio recording file"),
    pause_threshold: float = Form(
        default=DEFAULT_PAUSE_THRESHOLD_SECONDS,
        ge=0.1,
        le=5.0,
        description="Minimum duration in seconds to consider a pause (default 0.5s)",
    ),
    language: str | None = Form(
        default="en",
        description="Audio language code (e.g. 'en') or leave blank for auto-detect",
    ),
    transcriber: TranscriptionProvider = Depends(get_transcriber),
) -> AudioAnalysisResponse:
    """Handle audio upload, stream to safe temp storage, transcribe, and compute metrics."""
    settings = load_settings()
    temp_dir = settings.upload_temp_dir
    temp_file_path: str | None = None

    try:
        # 1. Validate file format and size, then stream to temporary file
        temp_file_path, _ = await save_and_validate_upload(
            file,
            temp_dir,
            max_bytes=settings.max_upload_size_bytes,
        )

        # 2. Run CPU-bound transcription on threadpool without blocking FastAPI event loop
        transcript, detected_lang, lang_prob, segments, words = await run_in_threadpool(
            _run_transcription_bounded,
            transcriber,
            temp_file_path,
            language if language else None,
        )

        # 3. Derive total audio duration from segments/words or container metadata
        speech_end = 0.0
        if segments:
            speech_end = max(seg.end for seg in segments)
        elif words:
            speech_end = max(w.end for w in words)

        container_duration = _probe_container_duration(temp_file_path) if temp_file_path else 0.0
        total_duration = max(speech_end, container_duration)

        # 4. Compute deterministic delivery metrics
        metrics = await run_in_threadpool(
            measure_recording,
            words=words,
            total_duration=total_duration,
            audio_path=temp_file_path,
            pause_threshold_seconds=pause_threshold,
        )

        return AudioAnalysisResponse(
            filename=file.filename or "recording",
            transcript=transcript,
            language=detected_lang,
            language_probability=lang_prob,
            metrics=metrics,
            segments=segments,
            words=words,
        )

    except HTTPException:
        # Re-raise known HTTP exceptions (e.g. format validation, file size)
        raise
    except TranscriptionUnavailableError as exc:
        logger.warning("Transcription provider unavailable: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception("Audio analysis failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while processing audio recording.",
        ) from exc

    finally:
        # Always remove temporary file from disk
        if temp_file_path and os.path.exists(temp_file_path):
            try:
                os.unlink(temp_file_path)
            except OSError:
                pass
