"""Repository layer for beta user accounts."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from app.storage.database import Database, get_database


class UserAlreadyExistsError(Exception):
    """Raised when registering an email that already exists."""


@dataclass(frozen=True)
class UserRecord:
    """Stored user record."""

    user_id: str
    email: str
    password_hash: str
    created_at: str


class UserRepository:
    """Data access layer for beta user accounts."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def create_user(self, email: str, password_hash: str) -> UserRecord:
        """Insert a new user record with unique email enforcement."""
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
                INSERT INTO users (user_id, email, password_hash, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, normalized_email, password_hash, created_at),
            )

        return UserRecord(
            user_id=user_id,
            email=normalized_email,
            password_hash=password_hash,
            created_at=created_at,
        )

    def get_user_by_email(self, email: str) -> UserRecord | None:
        """Fetch user by normalized email address."""
        normalized_email = email.strip().lower()
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT user_id, email, password_hash, created_at FROM users WHERE email = ?",
                (normalized_email,),
            ).fetchone()
            if not row:
                return None
            return UserRecord(
                user_id=row["user_id"],
                email=row["email"],
                password_hash=row["password_hash"],
                created_at=row["created_at"],
            )

    def get_user_by_id(self, user_id: str) -> UserRecord | None:
        """Fetch user by unique user_id."""
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT user_id, email, password_hash, created_at FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return None
            return UserRecord(
                user_id=row["user_id"],
                email=row["email"],
                password_hash=row["password_hash"],
                created_at=row["created_at"],
            )
