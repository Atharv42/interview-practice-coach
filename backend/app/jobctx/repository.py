"""Persistence for job contexts (owner-scoped)."""

from __future__ import annotations

import json
from typing import Any

from app.interview.repository import new_id, utcnow
from app.storage.database import Database, get_database

_COLUMNS = ("role_title", "company_name", "seniority", "jd_text", "company_notes")


class JobContextRepository:
    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def create(self, owner_id: str, values: dict[str, Any], parsed: dict[str, Any]) -> str:
        job_context_id = new_id("jc")
        now = utcnow()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO job_contexts (
                    job_context_id, owner_id, role_title, company_name, seniority, jd_text,
                    company_notes, parsed_json, parse_method, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'deterministic', ?, ?)
                """,
                (
                    job_context_id,
                    owner_id,
                    *(values.get(c) for c in _COLUMNS),
                    json.dumps(parsed, separators=(",", ":")),
                    now,
                    now,
                ),
            )
        return job_context_id

    def get(self, owner_id: str, job_context_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM job_contexts WHERE job_context_id = ? AND owner_id = ?",
                (job_context_id, owner_id),
            ).fetchone()
        return dict(row) if row else None

    def list(self, owner_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM job_contexts WHERE owner_id = ? "
                "ORDER BY created_at DESC, job_context_id DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def update(
        self, owner_id: str, job_context_id: str, values: dict[str, Any], parsed: dict[str, Any]
    ) -> None:
        assignments = ", ".join(f"{c} = ?" for c in values)
        with self.db.connection() as conn:
            conn.execute(
                f"UPDATE job_contexts SET {assignments}{', ' if assignments else ''}"
                "parsed_json = ?, updated_at = ? WHERE job_context_id = ? AND owner_id = ?",
                (
                    *values.values(),
                    json.dumps(parsed, separators=(",", ":")),
                    utcnow(),
                    job_context_id,
                    owner_id,
                ),
            )

    def delete(self, owner_id: str, job_context_id: str) -> bool:
        with self.db.connection() as conn:
            cur = conn.execute(
                "DELETE FROM job_contexts WHERE job_context_id = ? AND owner_id = ?",
                (job_context_id, owner_id),
            )
            if not cur.rowcount:
                return False
            conn.execute(
                "UPDATE interviews SET job_context_id = NULL "
                "WHERE owner_id = ? AND job_context_id = ?",
                (owner_id, job_context_id),
            )
            conn.execute(
                "UPDATE candidate_profiles SET default_job_context_id = NULL "
                "WHERE owner_id = ? AND default_job_context_id = ?",
                (owner_id, job_context_id),
            )
            conn.execute(
                "UPDATE questions SET source_job_context_id = NULL "
                "WHERE owner_id = ? AND source_job_context_id = ?",
                (owner_id, job_context_id),
            )
        return True
