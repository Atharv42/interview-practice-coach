"""Staging/beta authentication, per-user isolation, and WebSocket origin checks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, WebSocket, status

from app.config import Settings, load_settings

_EPHEMERAL_DEV_SECRET = secrets.token_hex(32)


def _signing_secret(cfg: Settings) -> str:
    """Resolve the HMAC signing secret (AUTH_SECRET only; never the shared beta token).

    Without AUTH_SECRET a per-process random secret is used, which is acceptable only in
    development (tokens stop working on restart). Staging/production refuse to issue user
    tokens without AUTH_SECRET (see ``Settings.user_tokens_enabled``).
    """
    if cfg.auth_secret:
        return cfg.auth_secret
    return _EPHEMERAL_DEV_SECRET


def hash_password(password: str) -> str:
    """Hash a password with PBKDF2-HMAC-SHA256 and a random 16-byte salt."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000
    ).hex()
    return f"pbkdf2_sha256$200000${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, iter_str, salt, expected = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
        ).hex()
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_access_token(
    user_id: str,
    email: str,
    settings: Settings | None = None,
    role: str = "candidate",
    token_version: int = 0,
) -> str:
    """Issue a signed HMAC-SHA256 bearer token bound to user_id and its token_version.

    ``tv`` lets the server revoke every outstanding token for a user (logout, password
    change, disable, role change) by incrementing ``users.token_version``.
    """
    cfg = settings or load_settings()
    now = int(time.time())
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "tv": int(token_version),
        "iat": now,
        "exp": now + cfg.auth_token_ttl_seconds,
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(
        _signing_secret(cfg).encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str, settings: Settings | None = None) -> dict[str, object] | None:
    """Verify HMAC signature and expiration on a user bearer token."""
    cfg = settings or load_settings()
    try:
        payload_b64, sig_b64 = token.strip().split(".", 1)
        expected_sig = hmac.new(
            _signing_secret(cfg).encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            return None

        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict) or not payload.get("sub"):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def _extract_bearer_or_key(
    authorization: str | None,
    x_beta_access_key: str | None,
) -> tuple[str | None, str | None]:
    """Extract raw bearer token and/or X-Beta-Access-Key header."""
    bearer: str | None = None
    if authorization:
        parts = authorization.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            bearer = parts[1].strip()
    key = x_beta_access_key.strip() if x_beta_access_key and x_beta_access_key.strip() else None
    return bearer, key


def verify_beta_key(candidate: str | None, settings: Settings | None = None) -> bool:
    """Constant-time check against configured BETA_ACCESS_TOKEN."""
    cfg = settings or load_settings()
    if not cfg.beta_access_token or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), cfg.beta_access_token.encode("utf-8"))


@dataclass(frozen=True)
class Principal:
    """Authenticated caller: owner workspace plus role."""

    owner_id: str
    role: str = "candidate"
    user_id: str | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def _load_user(user_id: str):
    from app.storage.user_repository import UserRepository

    return UserRepository().get_user_by_id(user_id)


def resolve_user_token(bearer: str, settings: Settings | None = None) -> Principal | None:
    """Validate a user bearer token against signature, expiry, and live account state."""
    cfg = settings or load_settings()
    if not cfg.user_tokens_enabled:
        return None
    payload = decode_access_token(bearer, cfg)
    if not payload or not isinstance(payload.get("sub"), str):
        return None
    user = _load_user(str(payload["sub"]))
    if user is None or not user.is_active:
        return None
    if int(payload.get("tv", 0)) != user.token_version:
        return None
    return Principal(owner_id=user.user_id, role=user.role, user_id=user.user_id)


def resolve_principal_from_credentials(
    bearer: str | None,
    beta_key: str | None,
    settings: Settings | None = None,
) -> Principal | None:
    """Resolve the authenticated principal from a user token or the shared beta token."""
    cfg = settings or load_settings()

    if bearer:
        principal = resolve_user_token(bearer, cfg)
        if principal:
            return principal

    candidate_key = beta_key or bearer
    if candidate_key and verify_beta_key(candidate_key, cfg):
        return Principal(owner_id="beta_admin")

    return None


def resolve_owner_from_credentials(
    bearer: str | None,
    beta_key: str | None,
    settings: Settings | None = None,
) -> str | None:
    """Resolve authenticated owner_id from signed user token or shared beta token."""
    cfg = settings or load_settings()

    # 1. Signed user HMAC token -> isolated per user_id (checked against live account state)
    if bearer:
        principal = resolve_user_token(bearer, cfg)
        if principal:
            return principal.owner_id

    # 2. Shared beta token (if configured) -> isolated 'beta_admin' workspace
    candidate_key = beta_key or bearer
    if candidate_key and verify_beta_key(candidate_key, cfg):
        return "beta_admin"

    return None


def get_current_owner(
    authorization: str | None = Header(default=None),
    x_beta_access_key: str | None = Header(default=None),
) -> str:
    """FastAPI dependency enforcing authorization and returning isolated owner_id."""
    cfg = load_settings()
    bearer, beta_key = _extract_bearer_or_key(authorization, x_beta_access_key)

    resolved_owner = resolve_owner_from_credentials(bearer, beta_key, cfg)
    if resolved_owner:
        return resolved_owner

    if not cfg.auth_required:
        return "local"

    if (
        cfg.is_production_like
        and not cfg.auth_secret_explicit
        and not cfg.allow_unauthenticated_access
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Beta access protection is enabled, but AUTH_SECRET or "
                "BETA_ACCESS_TOKEN is not configured."
            ),
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required. Sign in or provide a valid beta access token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_principal(
    authorization: str | None = Header(default=None),
    x_beta_access_key: str | None = Header(default=None),
) -> Principal:
    """FastAPI dependency returning the authenticated principal (owner + role)."""
    cfg = load_settings()
    bearer, beta_key = _extract_bearer_or_key(authorization, x_beta_access_key)
    principal = resolve_principal_from_credentials(bearer, beta_key, cfg)
    if principal:
        return principal
    owner = get_current_owner(authorization=authorization, x_beta_access_key=x_beta_access_key)
    return Principal(owner_id=owner)


def require_admin(principal: Principal = Depends(get_current_principal)) -> Principal:
    """FastAPI dependency allowing only authenticated users with the admin role."""
    if not principal.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required.",
        )
    return principal


def require_beta_access(
    authorization: str | None = Header(default=None),
    x_beta_access_key: str | None = Header(default=None),
) -> str:
    """Compatibility alias returning resolved owner_id."""
    return get_current_owner(authorization=authorization, x_beta_access_key=x_beta_access_key)


def is_websocket_origin_allowed(websocket: WebSocket, settings: Settings | None = None) -> bool:
    """Validate browser Origin header on WebSocket upgrade requests."""
    cfg = settings or load_settings()
    origin = (websocket.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return True
    if "*" in cfg.allowed_origins:
        return True
    return origin in cfg.allowed_origins


def verify_websocket_access(
    websocket: WebSocket, settings: Settings | None = None
) -> tuple[bool, str, str]:
    """Validate WebSocket Origin and credentials, returning (allowed, reason, owner_id)."""
    cfg = settings or load_settings()
    if not is_websocket_origin_allowed(websocket, cfg):
        return False, "WebSocket origin is not allowed.", ""

    bearer, beta_key = _extract_bearer_or_key(
        websocket.headers.get("authorization"),
        websocket.headers.get("x-beta-access-key"),
    )
    query_token = (websocket.query_params.get("token") or "").strip() or None
    owner = resolve_owner_from_credentials(bearer or query_token, beta_key or query_token, cfg)
    if owner:
        return True, "", owner

    if not cfg.auth_required:
        return True, "", "local"

    if (
        cfg.is_production_like
        and not cfg.auth_secret_explicit
        and not cfg.allow_unauthenticated_access
    ):
        return False, "AUTH_SECRET or BETA_ACCESS_TOKEN is not configured.", ""

    return False, "Valid user session or staging beta token is required.", ""


WS_AUTH_TIMEOUT_SECONDS = 5.0
WS_REQUIRED_MESSAGE = "Valid user session or staging beta token is required."


def websocket_wants_message_auth(websocket: WebSocket) -> bool:
    """Return True if the client asked to send credentials in its first message.

    Browsers cannot set Authorization headers on WebSocket upgrades. Sending the token as the
    first frame (``?auth=message``) keeps it out of URLs, proxy logs and access logs; the
    legacy ``?token=`` query parameter remains accepted for backward compatibility.
    """
    return (websocket.query_params.get("auth") or "").strip().lower() == "message"


def resolve_websocket_message_token(token: object, settings: Settings | None = None) -> str | None:
    """Resolve owner_id from a token delivered in a WebSocket ``auth`` message."""
    if not isinstance(token, str) or not token.strip():
        return None
    value = token.strip()
    return resolve_owner_from_credentials(value, value, settings)
