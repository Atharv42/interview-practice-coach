"""Administrator endpoints: user accounts, the audit trail, and LLM provider usage."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.auth import get_user_repo
from app.config import load_settings
from app.llm import LLMUsageRepository
from app.security import Principal, require_admin
from app.storage.user_repository import AuditRepository, UserRecord, UserRepository

router = APIRouter(prefix="/admin", tags=["Administration"])


class AdminUserView(BaseModel):
    """User account as seen by administrators (never includes password hashes)."""

    user_id: str
    email: str
    role: str
    status: str
    created_at: str


class AdminUserListResponse(BaseModel):
    total: int = Field(..., ge=0)
    limit: int
    offset: int
    users: list[AdminUserView] = Field(default_factory=list)


class UserStatusUpdate(BaseModel):
    status: Literal["active", "disabled"]


class UserRoleUpdate(BaseModel):
    role: Literal["candidate", "admin"]


class AuditEntryView(BaseModel):
    audit_id: str
    actor_id: str
    action: str
    target_type: str | None = None
    target_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class AuditListResponse(BaseModel):
    total: int = Field(..., ge=0)
    limit: int
    offset: int
    entries: list[AuditEntryView] = Field(default_factory=list)


def _view(user: UserRecord) -> AdminUserView:
    return AdminUserView(
        user_id=user.user_id,
        email=user.email,
        role=user.role,
        status=user.status,
        created_at=user.created_at,
    )


@router.get("/users", response_model=AdminUserListResponse, summary="List user accounts")
def list_users(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None, max_length=254, description="Email substring"),
    admin: Principal = Depends(require_admin),
    user_repo: UserRepository = Depends(get_user_repo),
) -> AdminUserListResponse:
    users, total = user_repo.list_users(limit=limit, offset=offset, search=search)
    return AdminUserListResponse(
        total=total, limit=limit, offset=offset, users=[_view(u) for u in users]
    )


@router.patch(
    "/users/{user_id}/status",
    response_model=AdminUserView,
    summary="Enable or disable an account (disabling revokes its tokens)",
)
def update_user_status(
    user_id: str,
    payload: UserStatusUpdate,
    admin: Principal = Depends(require_admin),
    user_repo: UserRepository = Depends(get_user_repo),
) -> AdminUserView:
    if admin.user_id == user_id and payload.status == "disabled":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Administrators cannot disable their own account.",
        )
    before = user_repo.get_user_by_id(user_id)
    if not before:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    updated = user_repo.set_status(user_id, payload.status)
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    AuditRepository(user_repo.db).record(
        actor_id=admin.owner_id,
        action="user.status_change",
        target_type="user",
        target_id=user_id,
        detail={"from": before.status, "to": updated.status},
    )
    return _view(updated)


@router.patch(
    "/users/{user_id}/role",
    response_model=AdminUserView,
    summary="Change an account's role (revokes its tokens)",
)
def update_user_role(
    user_id: str,
    payload: UserRoleUpdate,
    admin: Principal = Depends(require_admin),
    user_repo: UserRepository = Depends(get_user_repo),
) -> AdminUserView:
    if admin.user_id == user_id and payload.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Administrators cannot remove their own admin role.",
        )
    before = user_repo.get_user_by_id(user_id)
    if not before:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    updated = user_repo.set_role(user_id, payload.role)
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    AuditRepository(user_repo.db).record(
        actor_id=admin.owner_id,
        action="user.role_change",
        target_type="user",
        target_id=user_id,
        detail={"from": before.role, "to": updated.role},
    )
    return _view(updated)


@router.get("/audit-log", response_model=AuditListResponse, summary="Read the audit trail")
def list_audit_log(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: Principal = Depends(require_admin),
    user_repo: UserRepository = Depends(get_user_repo),
) -> AuditListResponse:
    entries, total = AuditRepository(user_repo.db).list_entries(limit=limit, offset=offset)
    return AuditListResponse(
        total=total,
        limit=limit,
        offset=offset,
        entries=[AuditEntryView(**e) for e in entries],
    )


class LLMProviderView(BaseModel):
    name: str
    model: str
    configured: bool
    role: Literal["primary", "fallback"]


class LLMUsageRow(BaseModel):
    provider: str
    model: str
    outcome: str
    calls: int
    input_tokens: int
    output_tokens: int
    avg_latency_ms: float


class LLMUsageResponse(BaseModel):
    providers: list[LLMProviderView] = Field(default_factory=list)
    since: str | None = None
    usage: list[LLMUsageRow] = Field(default_factory=list)


@router.get(
    "/llm-usage",
    response_model=LLMUsageResponse,
    summary="LLM provider configuration and aggregated call/token usage (no prompt content)",
)
def get_llm_usage(
    since: str | None = Query(
        default=None, max_length=40, description="ISO-8601 lower bound on created_at"
    ),
    admin: Principal = Depends(require_admin),
    user_repo: UserRepository = Depends(get_user_repo),
) -> LLMUsageResponse:
    cfg = load_settings()
    providers = [
        LLMProviderView(
            name="gemini",
            model=cfg.gemini_model,
            configured=bool(cfg.gemini_api_key),
            role="primary" if cfg.llm_primary_provider == "gemini" else "fallback",
        ),
        LLMProviderView(
            name="groq",
            model=cfg.groq_model,
            configured=bool(cfg.groq_api_key),
            role="primary" if cfg.llm_primary_provider == "groq" else "fallback",
        ),
    ]
    rows = LLMUsageRepository(user_repo.db).summary(since_iso=since)
    return LLMUsageResponse(
        providers=providers, since=since, usage=[LLMUsageRow(**r) for r in rows]
    )
