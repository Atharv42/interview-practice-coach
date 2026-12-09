"""Pydantic models for common API requests and responses."""

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = Field(..., description="Service health status", examples=["healthy"])
    version: str = Field(..., description="API version", examples=["0.1.0"])
    service: str = Field(default="interview-practice-coach", description="Service name")
    environment: str = Field(default="development", description="Runtime environment")
    auth_required: bool = Field(
        default=False, description="Whether staging beta access token is enforced"
    )
    database_status: str = Field(default="ok", description="Database connectivity status")
    database_backend: str = Field(
        default="sqlite", description="Active DB engine (sqlite/postgresql)"
    )
    whisper_model: str = Field(default="tiny", description="Configured faster-whisper model")
    whisper_loaded: bool = Field(default=False, description="Whether Whisper weights are loaded")
    transcription_mode: str = Field(
        default="local_whisper",
        description="Active transcription provider mode (local_whisper/external_api/unconfigured)",
    )
    low_memory_mode: bool = Field(default=False, description="Free-tier RAM guard enabled")
    ai_credentials_configured: bool = Field(
        default=False, description="Whether optional external AI credentials are configured"
    )
    demo_mode_enabled: bool = Field(default=True, description="Whether Safe Demo Mode is enabled")


class ReadinessResponse(BaseModel):
    status: str = Field(..., description="Readiness status ('ready' or 'degraded')")
    database: str = Field(..., description="SQLite database readiness")
    upload_temp_dir: str = Field(..., description="Temporary upload directory status")
    model_cache_dir: str = Field(..., description="Model cache directory status")
    auth_config: str = Field(..., description="Access control configuration status")


class RootResponse(BaseModel):
    message: str = Field(..., description="Welcome message")
    status: str = Field(default="success")
    version: str = Field(..., description="API version")
    docs_url: str = Field(default="/docs", description="Interactive API documentation URL")


class ErrorResponse(BaseModel):
    error: str = Field(..., description="High-level error classification")
    detail: str = Field(..., description="Detailed explanation of the error")
    context: dict[str, Any] | None = Field(default=None, description="Optional diagnostic context")
