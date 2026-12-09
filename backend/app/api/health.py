"""Health and readiness routes for container orchestration and uptime monitoring."""

import os

from fastapi import APIRouter, Response, status

from app.config import load_settings
from app.models.schemas import HealthResponse, ReadinessResponse
from app.pipeline.audio_transcriber import AudioTranscriber
from app.storage.database import get_database, is_postgres_url

router = APIRouter(tags=["Health"])


def _check_writable_dir(path: str) -> tuple[bool, str]:
    """Ensure directory exists and is writable."""
    try:
        os.makedirs(path, exist_ok=True)
        if os.access(path, os.W_OK):
            return True, "ok"
        return False, "not_writable"
    except OSError as exc:
        return False, f"error:{type(exc).__name__}"


@router.get("/health", response_model=HealthResponse, summary="Service health check")
def health_check() -> HealthResponse:
    """Return operational status and non-sensitive deployment metadata."""
    settings = load_settings()
    db_ok, db_msg = get_database().check_health()
    transcriber = AudioTranscriber.get_instance()
    db_backend = "postgresql" if is_postgres_url(settings.db_url) else "sqlite"

    if settings.transcription_provider == "external" or (
        settings.transcription_provider == "auto" and settings.external_transcription_configured
    ):
        tx_mode = "external_api"
    elif settings.enable_local_whisper:
        tx_mode = "local_whisper"
    else:
        tx_mode = "unconfigured"

    return HealthResponse(
        status="healthy" if db_ok else "degraded",
        version="0.1.0",
        service="interview-practice-coach-backend",
        environment=settings.environment,
        auth_required=settings.auth_required,
        database_status=db_msg,
        database_backend=db_backend,
        whisper_model=settings.whisper_model_size,
        whisper_loaded=transcriber.is_loaded,
        transcription_mode=tx_mode,
        low_memory_mode=settings.low_memory_mode,
        ai_credentials_configured=settings.ai_credentials_configured,
        demo_mode_enabled=settings.demo_mode_enabled,
    )


@router.get("/health/ready", response_model=ReadinessResponse, summary="Service readiness check")
def readiness_check(response: Response) -> ReadinessResponse:
    """Verify DB persistence, temp upload storage, model cache, and auth safety."""
    settings = load_settings()
    db_ok, db_msg = get_database().check_health()
    tmp_ok, tmp_msg = _check_writable_dir(settings.upload_temp_dir)
    if settings.enable_local_whisper and not settings.external_transcription_configured:
        cache_ok, cache_msg = _check_writable_dir(settings.model_cache_dir)
    else:
        cache_ok, cache_msg = True, "skipped_external_or_disabled"

    auth_ok = True
    auth_msg = "ok"
    if settings.auth_required and not settings.auth_secret_explicit:
        auth_ok = False
        auth_msg = "missing_auth_secret_or_beta_token"

    all_ready = db_ok and tmp_ok and cache_ok and auth_ok
    if not all_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if all_ready else "degraded",
        database=db_msg,
        upload_temp_dir=tmp_msg,
        model_cache_dir=cache_msg,
        auth_config=auth_msg,
    )
