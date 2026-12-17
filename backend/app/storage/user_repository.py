"""Repository layer for user accounts and the administrative audit log."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.storage.database import Database, get_database

USER_ROLES = ("candidate", "admin")
USER_STATUSES = ("active", "disabled")

_USER_COLUMNS = "user_id, email, password_hash, created_at, role, status, token_version"


class UserAlreadyExistsError(Exception):
    """Raised when registering an email that already exists."""


@dataclass(frozen=True)
class UserRecord:
    """Stored user record."""

    user_id: str
    email: str
    password_hash: str
    created_at: str
    role: str = "candidate"
    status: str = "active"
    token_version: int = 0

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def _row_to_user(row: Any) -> UserRecord:
    return UserRecord(
        user_id=row["user_id"],
        email=row["email"],
        password_hash=row["password_hash"],
        created_at=row["created_at"],
        role=row["role"] or "candidate",
        status=row["status"] or "active",
        token_version=int(row["token_version"] or 0),
    )


class UserRepository:
    """Data access layer for user accounts."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def create_user(self, email: str, password_hash: str, role: str = "candidate") -> UserRecord:
        """Insert a new user record with unique email enforcement."""
        if role not in USER_ROLES:
            raise ValueError(f"Unsupported role '{role}'.")
        normalized_email = email.strip().lower()
        user_id = f"usr_{uuid.uuid4().hex[:12]}"
        created_at = datetime.now(UTC).isoformat()

        with self.db.connection() as conn:
            existing = conn.execute(
                "SELECT user_id FROM users WHERE email = ?",
                (normalized_email,),
            ).fetchone()
            if existing:
                raise UserAlreadyExistsError("An account with this email already exists.")

            conn.execute(
                """
                INSERT INTO users (
                    user_id, email, password_hash, created_at, role, status, token_version
                )
                VALUES (?, ?, ?, ?, ?, 'active', 0)
                """,
                (user_id, normalized_email, password_hash, created_at, role),
            )

        return UserRecord(
            user_id=user_id,
            email=normalized_email,
            password_hash=password_hash,
            created_at=created_at,
            role=role,
        )

    def get_user_by_email(self, email: str) -> UserRecord | None:
        """Fetch user by normalized email address."""
        normalized_email = email.strip().lower()
        with self.db.connection() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE email = ?",
                (normalized_email,),
            ).fetchone()
            return _row_to_user(row) if row else None

    def get_user_by_id(self, user_id: str) -> UserRecord | None:
        """Fetch user by unique user_id."""
        with self.db.connection() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return _row_to_user(row) if row else None

    def list_users(
        self, limit: int = 50, offset: int = 0, search: str | None = None
    ) -> tuple[list[UserRecord], int]:
        """Return a page of users ordered by creation time, with the total count."""
        where = ""
        params: tuple[Any, ...] = ()
        if search and search.strip():
            where = "WHERE email LIKE ?"
            params = (f"%{search.strip().lower()}%",)
        with self.db.connection() as conn:
            total_row = conn.execute(f"SELECT COUNT(*) AS n FROM users {where}", params).fetchone()
            rows = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users {where} "
                "ORDER BY created_at ASC, user_id ASC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [_row_to_user(r) for r in rows], int(total_row["n"]) if total_row else 0

    def set_status(self, user_id: str, status: str) -> UserRecord | None:
        """Enable/disable a user. Disabling also revokes every outstanding token."""
        if status not in USER_STATUSES:
            raise ValueError(f"Unsupported status '{status}'.")
        with self.db.connection() as conn:
            cursor = conn.execute(
                "UPDATE users SET status = ?, token_version = token_version + 1 WHERE user_id = ?",
                (status, user_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_user_by_id(user_id)

    def set_role(self, user_id: str, role: str) -> UserRecord | None:
        """Change a user's role and revoke outstanding tokens (they carry the old role)."""
        if role not in USER_ROLES:
            raise ValueError(f"Unsupported role '{role}'.")
        with self.db.connection() as conn:
            cursor = conn.execute(
                "UPDATE users SET role = ?, token_version = token_version + 1 WHERE user_id = ?",
                (role, user_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_user_by_id(user_id)

    def revoke_tokens(self, user_id: str) -> int | None:
        """Invalidate every token issued so far for user_id; return the new version."""
        with self.db.connection() as conn:
            cursor = conn.execute(
                "UPDATE users SET token_version = token_version + 1 WHERE user_id = ?",
                (user_id,),
            )
            if cursor.rowcount == 0:
                return None
        user = self.get_user_by_id(user_id)
        return user.token_version if user else None

    def update_password(self, user_id: str, password_hash: str) -> UserRecord | None:
        """Replace the password hash and revoke every outstanding token."""
        with self.db.connection() as conn:
            cursor = conn.execute(
                "UPDATE users SET password_hash = ?, token_version = token_version + 1 "
                "WHERE user_id = ?",
                (password_hash, user_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_user_by_id(user_id)


class AuditRepository:
    """Append-only audit trail for administrative and security-relevant changes."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def record(
        self,
        actor_id: str,
        action: str,
        target_type: str | None = None,
        target_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> str:
        """Insert one audit entry. ``detail`` must not contain secrets or transcripts."""
        audit_id = f"aud_{uuid.uuid4().hex[:16]}"
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO audit_log (
                    audit_id, actor_id, action, target_type, target_id, detail_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    actor_id,
                    action,
                    target_type,
                    target_id,
                    json.dumps(detail or {}, separators=(",", ":"), sort_keys=True),
                    datetime.now(UTC).isoformat(),
                ),
            )
        return audit_id

    def list_entries(self, limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """Return the newest audit entries first, with the total count."""
        with self.db.connection() as conn:
            total_row = conn.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()
            rows = conn.execute(
                "SELECT audit_id, actor_id, action, target_type, target_id, detail_json, "
                "created_at FROM audit_log ORDER BY created_at DESC, audit_id DESC "
                "LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        entries = []
        for r in rows:
            entries.append(
                {
                    "audit_id": r["audit_id"],
                    "actor_id": r["actor_id"],
                    "action": r["action"],
                    "target_type": r["target_type"],
                    "target_id": r["target_id"],
                    "detail": json.loads(r["detail_json"] or "{}"),
                    "created_at": r["created_at"],
                }
            )
        return entries, int(total_row["n"]) if total_row else 0
