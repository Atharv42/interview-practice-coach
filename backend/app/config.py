"""Centralized runtime configuration for Interview Practice Coach backend."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


def _parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse boolean environment variable values cleanly."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 1) -> int:
    """Parse integer environment variable with lower-bound guard."""
    if value is None or not value.strip():
        return default
    try:
        return max(minimum, int(value.strip()))
    except ValueError:
        return default


def _parse_float(value: str | None, default: float, minimum: float = 0.0) -> float:
    """Parse float environment variable with lower-bound guard."""
    if value is None or not value.strip():
        return default
    try:
        return max(minimum, float(value.strip()))
    except ValueError:
        return default


def _parse_origins(raw: str | None) -> list[str]:
    """Parse comma-separated CORS / WebSocket allowed origins."""
    if not raw or not raw.strip():
        return [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]
    return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]


@dataclass(frozen=True)
class Settings:
    """Application settings resolved from environment variables."""

    environment: str
    host: str
    port: int
    log_level: str
    allowed_origins: list[str]
    enable_api_docs: bool

    # Access control & beta isolation
    beta_access_token: str
    auth_secret: str
    auth_token_ttl_seconds: int
    allow_unauthenticated_access: bool
    allow_open_registration: bool
    demo_mode_enabled: bool
    admin_emails: frozenset[str]
    auth_rate_limit_attempts: int
    auth_rate_limit_window_seconds: int

    # Database & connection pooling
    db_url: str
    db_pool_min_size: int
    db_pool_max_size: int
    db_connect_timeout: int

    # Transient upload & streaming limits
    upload_temp_dir: str
    max_upload_size_mb: int
    max_ws_audio_bytes: int
    max_ws_visual_frames: int

    # Speech transcription (local faster-whisper & optional external API)
    transcription_provider: str
    enable_local_whisper: bool
    low_memory_mode: bool
    whisper_model_size: str
    whisper_device: str
    whisper_compute_type: str
    whisper_cpu_threads: int
    whisper_download_root: str | None
    whisper_preload: bool
    max_concurrent_transcriptions: int
    transcription_api_url: str
    transcription_api_key: str
    transcription_api_model: str
    transcription_timeout_seconds: int

    # Optional external AI coaching credentials
    ai_coaching_provider: str
    ai_coaching_api_key: str
    ai_coaching_base_url: str
    ai_coaching_model: str

    # LLM provider layer (Gemini primary, Groq/OpenAI-compatible fallback)
    llm_primary_provider: str
    llm_fallback_provider: str
    gemini_api_key: str
    gemini_model: str
    gemini_base_url: str
    groq_api_key: str
    groq_model: str
    groq_base_url: str
    llm_timeout_seconds: float
    llm_max_retries: int
    llm_backoff_base_seconds: float
    llm_backoff_max_seconds: float
    llm_max_prompt_chars: int
    llm_max_output_tokens: int
    llm_max_response_chars: int
    llm_structured_reasks: int

    # Background jobs (single in-process worker; see app/interview/jobs.py)
    job_worker_enabled: bool
    job_worker_poll_seconds: float
    evaluation_kick_inline: bool

    # Resume & job context (WP4)
    resume_max_upload_mb: int
    resume_max_pages: int
    resume_max_text_chars: int
    resume_uploads_per_hour: int
    jd_max_chars: int
    question_generations_per_hour: int

    # Voice answers & communication metrics (WP8)
    voice_max_answer_seconds: int = 300
    voice_min_assess_words: int = 20
    voice_min_assess_seconds: float = 10.0

    # WebSocket protocol v2 (WP8): heartbeat, idle timeout, resume, backpressure
    ws_heartbeat_seconds: float = 15.0
    ws_idle_timeout_seconds: float = 90.0
    ws_resume_grace_seconds: float = 60.0
    ws_queue_size: int = 64
    ws_replay_buffer: int = 200

    @property
    def is_production_like(self) -> bool:
        """Return True when running in staging or production environments."""
        return self.environment in {"staging", "production"}

    @property
    def max_upload_size_bytes(self) -> int:
        """Return maximum allowed audio upload size in bytes."""
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def auth_required(self) -> bool:
        """Return True if private API endpoints require user or beta authentication."""
        if self.beta_access_token or self.auth_secret_explicit:
            return True
        return self.is_production_like and not self.allow_unauthenticated_access

    @property
    def auth_secret_explicit(self) -> bool:
        """Return True if AUTH_SECRET or BETA_ACCESS_TOKEN is configured."""
        return bool(os.getenv("AUTH_SECRET", "").strip() or self.beta_access_token)

    @property
    def user_tokens_enabled(self) -> bool:
        """Return True if per-user bearer tokens can be issued safely.

        Staging/production require a dedicated AUTH_SECRET: the shared BETA_ACCESS_TOKEN
        (an invite code handed to testers) is never used to sign user tokens.
        """
        return bool(self.auth_secret) or not self.is_production_like

    @property
    def ai_credentials_configured(self) -> bool:
        """Return True if at least one LLM provider (Gemini or Groq) has an API key."""
        return bool(self.gemini_api_key or self.groq_api_key)

    @property
    def external_transcription_configured(self) -> bool:
        """Return True if an external transcription API key is configured."""
        return bool(self.transcription_api_key)

    @property
    def model_cache_dir(self) -> str:
        """Return active Hugging Face / Whisper model cache directory."""
        if self.whisper_download_root:
            return self.whisper_download_root
        hf_home = os.getenv("HF_HOME", "").strip()
        if hf_home:
            return hf_home
        return str(Path.home() / ".cache" / "huggingface")


def load_settings() -> Settings:
    """Build Settings from current process environment variables."""
    environment = os.getenv("ENVIRONMENT", "development").strip().lower() or "development"
    is_prod_like = environment in {"staging", "production"}

    default_docs = not (environment == "production")
    enable_docs = _parse_bool(os.getenv("ENABLE_API_DOCS"), default=default_docs)

    beta_token = os.getenv("BETA_ACCESS_TOKEN", "").strip()
    auth_secret = os.getenv("AUTH_SECRET", "").strip()
    admin_emails = frozenset(
        e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()
    )
    allow_unauth = _parse_bool(
        os.getenv("ALLOW_UNAUTHENTICATED_ACCESS"),
        default=not is_prod_like,
    )
    allow_open_reg = _parse_bool(
        os.getenv("ALLOW_OPEN_REGISTRATION"),
        default=not bool(beta_token),
    )
    demo_mode = _parse_bool(os.getenv("DEMO_MODE_ENABLED"), default=True)

    from app.storage.database import resolve_db_path

    db_url = resolve_db_path()
    upload_temp_dir = os.getenv("UPLOAD_TEMP_DIR", "").strip() or str(
        Path(tempfile.gettempdir()) / "interview_practice_coach_uploads"
    )

    max_upload_mb = _parse_int(
        os.getenv("MAX_UPLOAD_SIZE_MB"), default=25 if is_prod_like else 50, minimum=1
    )
    max_ws_audio_bytes = _parse_int(
        os.getenv("MAX_WS_AUDIO_BYTES"),
        default=max_upload_mb * 1024 * 1024,
        minimum=1024 * 1024,
    )
    max_ws_frames = _parse_int(os.getenv("MAX_WS_VISUAL_FRAMES"), default=18000, minimum=60)

    low_memory_mode = _parse_bool(os.getenv("LOW_MEMORY_MODE"), default=is_prod_like)
    transcription_provider = os.getenv("TRANSCRIPTION_PROVIDER", "auto").strip().lower() or "auto"
    enable_local_whisper = _parse_bool(os.getenv("ENABLE_LOCAL_WHISPER"), default=True)
    whisper_download_root = os.getenv("WHISPER_DOWNLOAD_ROOT", "").strip() or None

    default_concurrency = 1 if is_prod_like else 2
    default_threads = 1 if is_prod_like else 2

    transcription_api_key = os.getenv("TRANSCRIPTION_API_KEY", "").strip()
    transcription_api_url = (
        os.getenv(
            "TRANSCRIPTION_API_URL",
            "https://api.groq.com/openai/v1/audio/transcriptions",
        ).strip()
        or "https://api.groq.com/openai/v1/audio/transcriptions"
    )
    transcription_api_model = (
        os.getenv("TRANSCRIPTION_API_MODEL", "whisper-large-v3-turbo").strip()
        or "whisper-large-v3-turbo"
    )

    # Legacy single-provider settings (OpenAI-compatible endpoint, Groq by default).
    # GEMINI_API_KEY is no longer folded into this key: it was being sent to Groq.
    ai_key = os.getenv("AI_COACHING_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip()
    ai_provider = os.getenv("AI_COACHING_PROVIDER", "auto").strip().lower() or "auto"
    ai_base_url = (
        os.getenv("AI_COACHING_BASE_URL", "https://api.groq.com/openai/v1").strip()
        or "https://api.groq.com/openai/v1"
    )
    ai_model = (
        os.getenv("AI_COACHING_MODEL", "llama-3.1-8b-instant").strip() or "llama-3.1-8b-instant"
    )

    # LLM provider layer. Model IDs are config-driven: providers retire models regularly.
    groq_key = os.getenv("GROQ_API_KEY", "").strip() or ai_key
    groq_base_url = os.getenv("GROQ_BASE_URL", "").strip() or ai_base_url
    groq_model = (
        os.getenv("GROQ_MODEL", "").strip()
        or os.getenv("AI_COACHING_MODEL", "").strip()
        or "llama-3.3-70b-versatile"
    )

    return Settings(
        environment=environment,
        host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
        port=_parse_int(os.getenv("PORT"), default=8000, minimum=1),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        allowed_origins=_parse_origins(os.getenv("ALLOWED_ORIGINS")),
        enable_api_docs=enable_docs,
        beta_access_token=beta_token,
        auth_secret=auth_secret,
        auth_token_ttl_seconds=_parse_int(
            os.getenv("AUTH_TOKEN_TTL_SECONDS"), default=86400, minimum=60
        ),
        allow_unauthenticated_access=allow_unauth,
        allow_open_registration=allow_open_reg,
        demo_mode_enabled=demo_mode,
        admin_emails=admin_emails,
        auth_rate_limit_attempts=_parse_int(
            os.getenv("AUTH_RATE_LIMIT_ATTEMPTS"), default=10, minimum=1
        ),
        auth_rate_limit_window_seconds=_parse_int(
            os.getenv("AUTH_RATE_LIMIT_WINDOW_SECONDS"), default=300, minimum=1
        ),
        db_url=db_url,
        db_pool_min_size=_parse_int(os.getenv("DB_POOL_MIN_SIZE"), default=0, minimum=0),
        db_pool_max_size=_parse_int(os.getenv("DB_POOL_MAX_SIZE"), default=5, minimum=1),
        db_connect_timeout=_parse_int(os.getenv("DB_CONNECT_TIMEOUT"), default=10, minimum=1),
        upload_temp_dir=upload_temp_dir,
        max_upload_size_mb=max_upload_mb,
        max_ws_audio_bytes=max_ws_audio_bytes,
        max_ws_visual_frames=max_ws_frames,
        transcription_provider=transcription_provider,
        enable_local_whisper=enable_local_whisper,
        low_memory_mode=low_memory_mode,
        whisper_model_size=os.getenv("WHISPER_MODEL_SIZE", "tiny").strip() or "tiny",
        whisper_device=os.getenv("WHISPER_DEVICE", "cpu").strip() or "cpu",
        whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip() or "int8",
        whisper_cpu_threads=_parse_int(
            os.getenv("WHISPER_CPU_THREADS"), default=default_threads, minimum=1
        ),
        whisper_download_root=whisper_download_root,
        whisper_preload=_parse_bool(os.getenv("WHISPER_PRELOAD"), default=False),
        max_concurrent_transcriptions=_parse_int(
            os.getenv("MAX_CONCURRENT_TRANSCRIPTIONS"),
            default=default_concurrency,
            minimum=1,
        ),
        transcription_api_url=transcription_api_url,
        transcription_api_key=transcription_api_key,
        transcription_api_model=transcription_api_model,
        transcription_timeout_seconds=_parse_int(
            os.getenv("TRANSCRIPTION_TIMEOUT_SECONDS"), default=45, minimum=5
        ),
        ai_coaching_provider=ai_provider,
        ai_coaching_api_key=ai_key,
        ai_coaching_base_url=ai_base_url,
        ai_coaching_model=ai_model,
        llm_primary_provider=os.getenv("LLM_PRIMARY_PROVIDER", "gemini").strip().lower()
        or "gemini",
        llm_fallback_provider=os.getenv("LLM_FALLBACK_PROVIDER", "groq").strip().lower(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.6-flash",
        gemini_base_url=(
            os.getenv("GEMINI_BASE_URL", "").strip()
            or "https://generativelanguage.googleapis.com/v1beta"
        ),
        groq_api_key=groq_key,
        groq_model=groq_model,
        groq_base_url=groq_base_url,
        llm_timeout_seconds=_parse_float(
            os.getenv("LLM_TIMEOUT_SECONDS"), default=20.0, minimum=1.0
        ),
        llm_max_retries=_parse_int(os.getenv("LLM_MAX_RETRIES"), default=2, minimum=0),
        llm_backoff_base_seconds=_parse_float(
            os.getenv("LLM_BACKOFF_BASE_SECONDS"), default=0.5, minimum=0.0
        ),
        llm_backoff_max_seconds=_parse_float(
            os.getenv("LLM_BACKOFF_MAX_SECONDS"), default=4.0, minimum=0.0
        ),
        llm_max_prompt_chars=_parse_int(
            os.getenv("LLM_MAX_PROMPT_CHARS"), default=24000, minimum=1000
        ),
        llm_max_output_tokens=_parse_int(
            os.getenv("LLM_MAX_OUTPUT_TOKENS"), default=1024, minimum=64
        ),
        llm_max_response_chars=_parse_int(
            os.getenv("LLM_MAX_RESPONSE_CHARS"), default=60000, minimum=1000
        ),
        llm_structured_reasks=_parse_int(os.getenv("LLM_STRUCTURED_REASKS"), default=1, minimum=0),
        job_worker_enabled=_parse_bool(os.getenv("JOB_WORKER_ENABLED"), default=True),
        job_worker_poll_seconds=_parse_float(
            os.getenv("JOB_WORKER_POLL_SECONDS"), default=3.0, minimum=0.5
        ),
        evaluation_kick_inline=_parse_bool(os.getenv("EVALUATION_KICK_INLINE"), default=True),
        resume_max_upload_mb=_parse_int(os.getenv("RESUME_MAX_UPLOAD_MB"), default=5, minimum=1),
        resume_max_pages=_parse_int(os.getenv("RESUME_MAX_PAGES"), default=10, minimum=1),
        resume_max_text_chars=_parse_int(
            os.getenv("RESUME_MAX_TEXT_CHARS"), default=50000, minimum=2000
        ),
        resume_uploads_per_hour=_parse_int(
            os.getenv("RESUME_UPLOADS_PER_HOUR"), default=20, minimum=1
        ),
        jd_max_chars=_parse_int(os.getenv("JD_MAX_CHARS"), default=20000, minimum=1000),
        question_generations_per_hour=_parse_int(
            os.getenv("QUESTION_GENERATIONS_PER_HOUR"), default=30, minimum=1
        ),
        voice_max_answer_seconds=_parse_int(
            os.getenv("VOICE_MAX_ANSWER_SECONDS"), default=300, minimum=10
        ),
        voice_min_assess_words=_parse_int(
            os.getenv("VOICE_MIN_ASSESS_WORDS"), default=20, minimum=1
        ),
        voice_min_assess_seconds=_parse_float(
            os.getenv("VOICE_MIN_ASSESS_SECONDS"), default=10.0, minimum=1.0
        ),
        ws_heartbeat_seconds=_parse_float(
            os.getenv("WS_HEARTBEAT_SECONDS"), default=15.0, minimum=0.05
        ),
        ws_idle_timeout_seconds=_parse_float(
            os.getenv("WS_IDLE_TIMEOUT_SECONDS"), default=90.0, minimum=0.2
        ),
        ws_resume_grace_seconds=_parse_float(
            os.getenv("WS_RESUME_GRACE_SECONDS"), default=60.0, minimum=0.0
        ),
        ws_queue_size=_parse_int(os.getenv("WS_QUEUE_SIZE"), default=64, minimum=4),
        ws_replay_buffer=_parse_int(os.getenv("WS_REPLAY_BUFFER"), default=200, minimum=10),
    )
