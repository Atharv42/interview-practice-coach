"""Routes for beta authentication, user isolation, and access configuration."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field

from app.config import load_settings
from app.security import (
    _extract_bearer_or_key,
    create_access_token,
    get_current_owner,
    hash_password,
    resolve_owner_from_credentials,
    verify_beta_key,
    verify_password,
)
from app.storage.database import is_postgres_url
from app.storage.user_repository import UserAlreadyExistsError, UserRepository

router = APIRouter(prefix="/auth", tags=["Access Control"])

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def get_user_repo() -> UserRepository:
    """Dependency provider for UserRepository."""
    return UserRepository()


class AccessStatusResponse(BaseModel):
    """Non-sensitive status of staging/beta access and capability flags."""

    environment: str
    auth_required: bool
    access_configured: bool
    multi_user_isolation: bool = Field(
        default=True,
        description="True: sessions are isolated by authenticated owner_id.",
    )
    registration_enabled: bool
    invite_code_required: bool
    demo_mode_enabled: bool
    database_backend: str
    transcription_mode: str
    notice: str


class RegisterRequest(BaseModel):
    """Payload to register an isolated beta account."""

    email: str = Field(..., min_length=5, max_length=254)
    password: str = Field(..., min_length=8, max_length=128)
    invite_code: str | None = Field(default=None, max_length=128)


class LoginRequest(BaseModel):
    """Payload to sign in to an existing beta account."""

    email: str = Field(..., min_length=5, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)


class AuthTokenResponse(BaseModel):
    """Signed bearer token and isolated user summary."""

    access_token: str
    token_type: str = "bearer"
    user_id: str
    email: str
    expires_in_seconds: int


class AccessVerifyResponse(BaseModel):
    """Result of validating a beta access token or user bearer token."""

    authenticated: bool
    owner_id: str
    message: str


@router.get("/status", response_model=AccessStatusResponse, summary="Check beta access status")
def get_access_status() -> AccessStatusResponse:
    """Return deployment access mode and non-sensitive capability flags."""
    cfg = load_settings()
    db_backend = "postgresql" if is_postgres_url(cfg.db_url) else "sqlite"

    if cfg.transcription_provider == "external" or (
        cfg.transcription_provider == "auto" and cfg.external_transcription_configured
    ):
        tx_mode = "external_api"
    elif cfg.enable_local_whisper:
        tx_mode = "local_whisper"
    else:
        tx_mode = "unconfigured"

    invite_required = bool(cfg.beta_access_token) and not cfg.allow_open_registration
    access_configured = bool(cfg.auth_secret_explicit) or not cfg.auth_required

    if cfg.auth_required and not cfg.auth_secret_explicit:
        notice = (
            "Staging/production mode is missing AUTH_SECRET or BETA_ACCESS_TOKEN. "
            "Protected endpoints remain locked until configured."
        )
    elif cfg.auth_required:
        notice = (
            "Beta access protection active. Sign in or register for an isolated workspace; "
            "each account can only view and delete its own sessions."
        )
    else:
        notice = (
            "Local development mode. "
            "Set AUTH_SECRET and BETA_ACCESS_TOKEN before deploying publicly."
        )

    return AccessStatusResponse(
        environment=cfg.environment,
        auth_required=cfg.auth_required,
        access_configured=access_configured,
        multi_user_isolation=True,
        registration_enabled=True,
        invite_code_required=invite_required,
        demo_mode_enabled=cfg.demo_mode_enabled,
        database_backend=db_backend,
        transcription_mode=tx_mode,
        notice=notice,
    )


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register an isolated beta user account",
)
def register_user(
    payload: RegisterRequest,
    user_repo: UserRepository = Depends(get_user_repo),
) -> AuthTokenResponse:
    """Create a beta account isolated by owner_id, gated by BETA_ACCESS_TOKEN when set."""
    cfg = load_settings()
    if (
        cfg.is_production_like
        and not cfg.auth_secret_explicit
        and not cfg.allow_unauthenticated_access
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication secrets are not configured on the server.",
        )

    if cfg.beta_access_token and not cfg.allow_open_registration:
        if not verify_beta_key(payload.invite_code, cfg):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Valid beta invite code is required to create an account.",
            )

    email = payload.email.strip().lower()
    if not EMAIL_REGEX.match(email):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid email address.",
        )

    try:
        user = user_repo.create_user(email=email, password_hash=hash_password(payload.password))
    except UserAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc

    token = create_access_token(user.user_id, user.email, cfg)
    return AuthTokenResponse(
        access_token=token,
        user_id=user.user_id,
        email=user.email,
        expires_in_seconds=cfg.auth_token_ttl_seconds,
    )


@router.post("/login", response_model=AuthTokenResponse, summary="Sign in to beta account")
def login_user(
    payload: LoginRequest,
    user_repo: UserRepository = Depends(get_user_repo),
) -> AuthTokenResponse:
    """Authenticate email/password and return a signed bearer token."""
    cfg = load_settings()
    if (
        cfg.is_production_like
        and not cfg.auth_secret_explicit
        and not cfg.allow_unauthenticated_access
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication secrets are not configured on the server.",
        )

    user = user_repo.get_user_by_email(payload.email)
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    token = create_access_token(user.user_id, user.email, cfg)
    return AuthTokenResponse(
        access_token=token,
        user_id=user.user_id,
        email=user.email,
        expires_in_seconds=cfg.auth_token_ttl_seconds,
    )


@router.post("/verify", response_model=AccessVerifyResponse, summary="Verify bearer or beta token")
def verify_access(
    authorization: str | None = Header(default=None),
    x_beta_access_key: str | None = Header(default=None),
) -> AccessVerifyResponse:
    """Verify a user bearer token or BETA_ACCESS_TOKEN against server configuration."""
    cfg = load_settings()
    if not cfg.auth_required:
        return AccessVerifyResponse(
            authenticated=True,
            owner_id="local",
            message="Access gate is disabled in development mode.",
        )
    if not cfg.auth_secret_explicit:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AUTH_SECRET or BETA_ACCESS_TOKEN is not configured on the server.",
        )

    bearer, beta_key = _extract_bearer_or_key(authorization, x_beta_access_key)
    owner_id = resolve_owner_from_credentials(bearer, beta_key, cfg)
    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
        )

    return AccessVerifyResponse(
        authenticated=True,
        owner_id=owner_id,
        message="Access verified.",
    )


@router.get("/me", summary="Get current authenticated workspace identity")
def get_me(owner_id: str = Depends(get_current_owner)) -> dict[str, str]:
    """Return resolved isolated owner_id for the active token."""
    return {"owner_id": owner_id}
