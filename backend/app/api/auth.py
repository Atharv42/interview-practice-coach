"""Routes for beta authentication, user isolation, and access configuration."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.config import load_settings
from app.rate_limit import auth_rate_limiter
from app.security import (
    Principal,
    _extract_bearer_or_key,
    create_access_token,
    get_current_principal,
    hash_password,
    resolve_owner_from_credentials,
    verify_beta_key,
    verify_password,
)
from app.storage.database import is_postgres_url
from app.storage.user_repository import (
    AuditRepository,
    UserAlreadyExistsError,
    UserRecord,
    UserRepository,
)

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
    role: str = "candidate"
    expires_in_seconds: int


class LogoutResponse(BaseModel):
    """Result of a logout (token revocation) request."""

    revoked: bool
    message: str


class ChangePasswordRequest(BaseModel):
    """Payload to change the signed-in user's password."""

    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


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
        registration_enabled=cfg.user_tokens_enabled,
        invite_code_required=invite_required,
        demo_mode_enabled=cfg.demo_mode_enabled,
        database_backend=db_backend,
        transcription_mode=tx_mode,
        notice=notice,
    )


def _require_user_tokens(cfg) -> None:
    """Refuse to issue user tokens when the server cannot sign them safely."""
    if (
        cfg.is_production_like
        and not cfg.auth_secret_explicit
        and not cfg.allow_unauthenticated_access
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication secrets are not configured on the server.",
        )
    if not cfg.user_tokens_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "User accounts require AUTH_SECRET in staging/production. "
                "BETA_ACCESS_TOKEN is not used to sign user tokens."
            ),
        )


def _enforce_rate_limit(request: Request, scope: str, email: str) -> None:
    """Throttle credential attempts per client IP and per email address."""
    cfg = load_settings()
    client_ip = request.client.host if request.client else "unknown"
    for key in (f"{scope}:ip:{client_ip}", f"{scope}:email:{email.strip().lower()}"):
        allowed, retry_after = auth_rate_limiter.hit(
            key, cfg.auth_rate_limit_attempts, cfg.auth_rate_limit_window_seconds
        )
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Please wait before trying again.",
                headers={"Retry-After": str(retry_after)},
            )


def _issue_token(user: UserRecord, cfg) -> AuthTokenResponse:
    token = create_access_token(
        user.user_id, user.email, cfg, role=user.role, token_version=user.token_version
    )
    return AuthTokenResponse(
        access_token=token,
        user_id=user.user_id,
        email=user.email,
        role=user.role,
        expires_in_seconds=cfg.auth_token_ttl_seconds,
    )


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register an isolated beta user account",
)
def register_user(
    payload: RegisterRequest,
    request: Request,
    user_repo: UserRepository = Depends(get_user_repo),
) -> AuthTokenResponse:
    """Create a beta account isolated by owner_id, gated by BETA_ACCESS_TOKEN when set."""
    cfg = load_settings()
    _require_user_tokens(cfg)
    _enforce_rate_limit(request, "register", payload.email)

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

    role = "admin" if email in cfg.admin_emails else "candidate"
    try:
        user = user_repo.create_user(
            email=email, password_hash=hash_password(payload.password), role=role
        )
    except UserAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc

    if role == "admin":
        AuditRepository(user_repo.db).record(
            actor_id="system",
            action="user.role_bootstrap",
            target_type="user",
            target_id=user.user_id,
            detail={"role": "admin", "source": "ADMIN_EMAILS"},
        )
    return _issue_token(user, cfg)


@router.post("/login", response_model=AuthTokenResponse, summary="Sign in to beta account")
def login_user(
    payload: LoginRequest,
    request: Request,
    user_repo: UserRepository = Depends(get_user_repo),
) -> AuthTokenResponse:
    """Authenticate email/password and return a signed bearer token."""
    cfg = load_settings()
    _require_user_tokens(cfg)
    _enforce_rate_limit(request, "login", payload.email)

    user = user_repo.get_user_by_email(payload.email)
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    if not user.is_active:
        # Same message as bad credentials: do not reveal account state to the caller.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if user.email in cfg.admin_emails and not user.is_admin:
        promoted = user_repo.set_role(user.user_id, "admin")
        if promoted:
            AuditRepository(user_repo.db).record(
                actor_id="system",
                action="user.role_bootstrap",
                target_type="user",
                target_id=user.user_id,
                detail={"role": "admin", "source": "ADMIN_EMAILS"},
            )
            user = promoted

    return _issue_token(user, cfg)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="Sign out by revoking every token issued to this account",
)
def logout_user(
    principal: Principal = Depends(get_current_principal),
    user_repo: UserRepository = Depends(get_user_repo),
) -> LogoutResponse:
    """Revoke all outstanding tokens for the caller (stateless tokens are version-bound)."""
    if not principal.user_id:
        return LogoutResponse(revoked=False, message="No user account token to revoke.")
    user_repo.revoke_tokens(principal.user_id)
    return LogoutResponse(revoked=True, message="Signed out. All sessions for this account ended.")


@router.post(
    "/change-password",
    response_model=AuthTokenResponse,
    summary="Change password; revokes all other sessions and returns a fresh token",
)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    user_repo: UserRepository = Depends(get_user_repo),
) -> AuthTokenResponse:
    """Verify the current password, store the new hash, and rotate the token version."""
    cfg = load_settings()
    if not principal.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password change requires a signed-in user account.",
        )
    user = user_repo.get_user_by_id(principal.user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account not found.")
    _enforce_rate_limit(request, "change_password", user.email)
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect.",
        )
    updated = user_repo.update_password(user.user_id, hash_password(payload.new_password))
    if not updated:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account not found.")
    return _issue_token(updated, cfg)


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
def get_me(principal: Principal = Depends(get_current_principal)) -> dict[str, str | None]:
    """Return the resolved isolated owner_id and role for the active token."""
    return {"owner_id": principal.owner_id, "role": principal.role, "user_id": principal.user_id}
