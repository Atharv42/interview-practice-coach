"""Persistence for candidate profiles (one row per owner)."""

from __future__ import annotations

import json
from typing import Any

from app.interview.repository import utcnow
from app.storage.database import Database, get_database

_COLUMNS = (
    "display_name",
    "target_role",
    "years_experience",
    "skills_json",
    "default_resume_id",
    "default_job_context_id",
)


class ProfileRepository:
    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def get_or_create(self, owner_id: str) -> dict[str, Any]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM candidate_profiles WHERE owner_id = ?", (owner_id,)
            ).fetchone()
            if row is None:
                now = utcnow()
                conn.execute(
                    "INSERT INTO candidate_profiles (owner_id, skills_json, created_at, updated_at)"
                    " VALUES (?, '[]', ?, ?) ON CONFLICT (owner_id) DO NOTHING",
                    (owner_id, now, now),
                )
                row = conn.execute(
                    "SELECT * FROM candidate_profiles WHERE owner_id = ?", (owner_id,)
                ).fetchone()
        item = dict(row)
        item["skills"] = json.loads(item.pop("skills_json") or "[]")
        return item

    def update(self, owner_id: str, values: dict[str, Any]) -> None:
        self.get_or_create(owner_id)
        if "skills" in values:
            values = {**values, "skills_json": json.dumps(values.pop("skills") or [])}
        values = {k: v for k, v in values.items() if k in _COLUMNS}
        if not values:
            return
        assignments = ", ".join(f"{c} = ?" for c in values)
        with self.db.connection() as conn:
            conn.execute(
                f"UPDATE candidate_profiles SET {assignments}, updated_at = ? WHERE owner_id = ?",
                (*values.values(), utcnow(), owner_id),
            )
