"""Main FastAPI application entrypoint for Interview Practice Coach."""

import asyncio
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager

# PyAV >= 14 compatibility: faster-whisper calls av.open(..., metadata_errors="ignore"),
# which was deprecated and removed in recent PyAV versions. We wrap av.open to filter it.
try:
    import av

    _orig_av_open = av.open

    def _compat_av_open(*args, **kwargs):
        kwargs.pop("metadata_errors", None)
        return _orig_av_open(*args, **kwargs)

    av.open = _compat_av_open
except ImportError:
    pass

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.admin import router as admin_router
from app.api.analytics import router as analytics_router
from app.api.audio import router as audio_router
from app.api.auth import router as auth_router
from app.api.coaching import router as coaching_router
from app.api.demo import router as demo_router
from app.api.health import router as health_router
from app.api.interviews import router as interviews_router
from app.api.job_contexts import router as job_contexts_router
from app.api.presentation import router as presentation_router
from app.api.profile import router as profile_router
from app.api.questions import router as questions_router
from app.api.questions_v2 import router as questions_v2_router
from app.api.resumes import router as resumes_router
from app.api.sessions import router as sessions_router
from app.api.streaming import router as streaming_router
from app.api.visual import router as visual_router
from app.config import load_settings
from app.interview.jobs import job_worker_loop
from app.models.schemas import RootResponse
from app.pipeline.audio_transcriber import AudioTranscriber
from app.security import get_current_owner
from app.storage.database import DatabaseConnectionError, get_database, mask_dsn

APP_TITLE = "Interview Practice Coach API"
APP_DESCRIPTION = (
    "Objective feedback backend for interview delivery mechanics "
    "(speaking pace, filler words, pauses, and geometric visual indicators). "
    "Does not infer emotions or personality."
)
APP_VERSION = "0.1.0"

logger = logging.getLogger(__name__)


def _sweep_stale_temp_uploads(temp_dir: str) -> None:
    """Remove leftover transient upload files from previous unexpected exits."""
    if not os.path.isdir(temp_dir):
        return
    try:
        for entry in os.scandir(temp_dir):
            if entry.is_file() and entry.name.startswith(("upload_", "ws_upload_")):
                try:
                    os.unlink(entry.path)
                except OSError:
                    pass
    except OSError:
        pass


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    """Initialize persistence, validate temp storage, optionally warm Whisper, and clean up."""
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    # 1. Verify database connectivity & migrations (graceful if serverless DB is waking up)
    db = get_database()
    db_ok, db_msg = db.check_health()
    schema_ver = 0
    if db_ok:
        try:
            schema_ver = db.get_schema_version()
        except Exception:
            schema_ver = 0
    else:
        logger.error("Database initialization check failed: %s", db_msg)

    # 2. Prepare temporary upload dir and clean stale audio temp files
    os.makedirs(settings.upload_temp_dir, exist_ok=True)
    _sweep_stale_temp_uploads(settings.upload_temp_dir)

    # 3. Ensure model cache dir exists when local Whisper is enabled
    if settings.enable_local_whisper and not settings.external_transcription_configured:
        os.makedirs(settings.model_cache_dir, exist_ok=True)

    # 4. Log non-sensitive deployment summary (passwords in DSN always masked)
    logger.info(
        "Starting %s v%s (env=%s, backend=%s, db=%s, schema_v=%s, temp_dir=%s, "
        "tx_provider=%s, whisper=%s, low_mem=%s, auth_required=%s, ai_creds=%s, origins=%d)",
        APP_TITLE,
        APP_VERSION,
        settings.environment,
        "postgresql" if db.is_postgres else "sqlite",
        mask_dsn(db.db_path),
        schema_ver,
        settings.upload_temp_dir,
        settings.transcription_provider,
        settings.whisper_model_size,
        settings.low_memory_mode,
        settings.auth_required,
        settings.ai_credentials_configured,
        len(settings.allowed_origins),
    )

    if settings.is_production_like and not settings.auth_secret_explicit:
        if settings.allow_unauthenticated_access:
            logger.warning(
                "ALLOW_UNAUTHENTICATED_ACCESS is enabled in %s environment without "
                "AUTH_SECRET or BETA_ACCESS_TOKEN. Do not expose candidate data publicly.",
                settings.environment,
            )
        else:
            logger.warning(
                "Running in %s mode without AUTH_SECRET/BETA_ACCESS_TOKEN; /api/v1 endpoints "
                "will fail closed until configured.",
                settings.environment,
            )

    if not settings.ai_credentials_configured:
        logger.info(
            "No external AI coaching API key configured; using deterministic rule-based coaching."
        )

    # 5. Optional Whisper model warm-up (off by default to keep Render RAM/boot footprint low)
    if (
        settings.whisper_preload
        and settings.enable_local_whisper
        and not settings.external_transcription_configured
    ):
        try:
            await run_in_threadpool(AudioTranscriber.get_instance().ensure_loaded)
        except Exception as exc:
            logger.warning("Optional Whisper preload failed (will retry lazily): %s", exc)

    # 6. Background job worker (evaluations). Single in-process worker; jobs persist in the DB.
    worker_stop = asyncio.Event()
    worker_task: asyncio.Task | None = None
    if settings.job_worker_enabled:
        worker_task = asyncio.create_task(
            job_worker_loop(settings.job_worker_poll_seconds, worker_stop)
        )

    yield

    # Finalise live-practice streams parked for reconnection (WebSocket v2).
    from app.api.ws_v2 import registry as ws_v2_registry

    await ws_v2_registry.finalize_all()

    if worker_task is not None:
        worker_stop.set()
        try:
            await asyncio.wait_for(worker_task, timeout=10)
        except (TimeoutError, asyncio.CancelledError):  # pragma: no cover
            worker_task.cancel()

    logger.info("Shutting down %s; sweeping temp uploads and closing database.", APP_TITLE)
    _sweep_stale_temp_uploads(settings.upload_temp_dir)
    db.close()


_initial_settings = load_settings()

app = FastAPI(
    title=APP_TITLE,
    description=APP_DESCRIPTION,
    version=APP_VERSION,
    docs_url="/docs" if _initial_settings.enable_api_docs else None,
    redoc_url="/redoc" if _initial_settings.enable_api_docs else None,
    openapi_url="/openapi.json" if _initial_settings.enable_api_docs else None,
    lifespan=lifespan,
)

# CORS configuration (avoid invalid wildcard + allow_credentials=True combination)
_allow_creds = "*" not in _initial_settings.allowed_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=_initial_settings.allowed_origins,
    allow_credentials=_allow_creds,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Beta-Access-Key",
        "X-Request-ID",
        "Idempotency-Key",
    ],
    expose_headers=["X-Request-ID"],
)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """Attach a correlation ID to every response (reuses a safe inbound X-Request-ID)."""
    inbound = request.headers.get("x-request-id", "")
    request_id = inbound if _REQUEST_ID_RE.match(inbound) else uuid.uuid4().hex
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "error": "Validation Error",
            "detail": "The request body or parameters failed validation.",
            "context": {"errors": exc.errors()},
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": "HTTP Error",
            "detail": exc.detail,
            "context": {"status_code": exc.status_code},
        },
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(DatabaseConnectionError)
async def database_exception_handler(request: Request, exc: DatabaseConnectionError):
    logger.error("Database connection error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "error": "Database Unavailable",
            "detail": "Database is temporarily unavailable or waking up. Please retry shortly.",
            "context": {"status_code": 503},
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": "Internal Server Error",
            "detail": "An unexpected server error occurred.",
            "context": {"status_code": 500},
        },
    )


# Public routes (health, auth, and safe read-only demo)
app.include_router(health_router)
app.include_router(auth_router, prefix="/api/v1")
app.include_router(demo_router, prefix="/api/v1")

# Protected modular routers (enforces user isolation / beta token)
_beta_deps = [Depends(get_current_owner)]
app.include_router(audio_router, prefix="/api/v1", dependencies=_beta_deps)
app.include_router(visual_router, prefix="/api/v1", dependencies=_beta_deps)
app.include_router(analytics_router, prefix="/api/v1", dependencies=_beta_deps)
app.include_router(sessions_router, prefix="/api/v1", dependencies=_beta_deps)
app.include_router(streaming_router, prefix="/api/v1")
app.include_router(coaching_router, prefix="/api/v1", dependencies=_beta_deps)
app.include_router(questions_router, prefix="/api/v1", dependencies=_beta_deps)
app.include_router(admin_router, prefix="/api/v1")
app.include_router(interviews_router, prefix="/api/v2", dependencies=_beta_deps)
app.include_router(job_contexts_router, prefix="/api/v2", dependencies=_beta_deps)
app.include_router(resumes_router, prefix="/api/v2", dependencies=_beta_deps)
app.include_router(profile_router, prefix="/api/v2", dependencies=_beta_deps)
app.include_router(questions_v2_router, prefix="/api/v2", dependencies=_beta_deps)
app.include_router(presentation_router, prefix="/api/v2", dependencies=_beta_deps)


@app.get("/", response_model=RootResponse, summary="API Root")
def root() -> RootResponse:
    """Root endpoint welcoming clients and directing them to API documentation."""
    cfg = load_settings()
    return RootResponse(
        message="Interview Practice Coach backend is running!",
        status="success",
        version=APP_VERSION,
        docs_url="/docs" if cfg.enable_api_docs else "",
    )
