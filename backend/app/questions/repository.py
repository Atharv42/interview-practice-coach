"""Persistence for the v2 question bank.

Rows with ``owner_id`` NULL are the shared approved bank; rows with an owner are private to
that owner (generated or user-entered). Every read is owner-scoped: an owner sees the shared
bank plus their own rows, never another owner's.
"""

from __future__ import annotations

import json
from typing import Any

from app.interview.repository import new_id, utcnow
from app.questions.metadata import (
    APPROVED_BANK,
    DEFAULT_COMPETENCIES,
    rubric_ref,
)
from app.questions.text import normalize
from app.storage.database import ConnectionAdapter, Database, get_database

_JSON_FIELDS = ("role_tags", "skills", "competencies", "expected_concepts", "grounding")


def _row(row: Any) -> dict[str, Any]:
    item = dict(row)
    for name in _JSON_FIELDS:
        item[name] = json.loads(item.pop(f"{name}_json") or "[]")
    return item


def seed_approved_bank(conn: ConnectionAdapter) -> None:
    """Insert the curated v1 questions as approved bank rows, preserving their IDs."""
    from app.pipeline.question_bank import QUESTION_REGISTRY
    from app.skills import find_skills

    now = utcnow()
    for position, q in enumerate(QUESTION_REGISTRY):
        conn.execute(
            """
            INSERT INTO questions (
                question_id, owner_id, text, normalized_text, question_type, category_label,
                difficulty, role_tags_json, skills_json, competencies_json,
                expected_concepts_json, grounding_json, rubric_ref, context_hint,
                target_duration_seconds, provenance, lifecycle, position, created_at, updated_at
            ) VALUES (?, NULL, ?, ?, ?, ?, ?, '[]', ?, ?, '[]', '[]', ?, ?, ?, ?, 'approved',
                      ?, ?, ?)
            ON CONFLICT (question_id) DO NOTHING
            """,
            (
                q.id,
                q.title,
                normalize(q.title),
                q.category,
                q.category_label,
                q.difficulty,
                json.dumps(find_skills(f"{q.title} {q.context_hint}")),
                json.dumps(DEFAULT_COMPETENCIES.get(q.category, [])),
                rubric_ref(q.category),
                q.context_hint,
                q.target_duration_seconds,
                APPROVED_BANK,
                position,
                now,
                now,
            ),
        )


class QuestionRepository:
    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def get(self, owner_id: str, question_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM questions WHERE question_id = ? "
                "AND (owner_id IS NULL OR owner_id = ?)",
                (question_id, owner_id),
            ).fetchone()
        return _row(row) if row else None

    def list(
        self,
        owner_id: str,
        *,
        question_types: tuple[str, ...] | None = None,
        difficulty: str | None = None,
        lifecycles: tuple[str, ...] = ("approved",),
        provenance: str | None = None,
        job_context_id: str | None = None,
        search: str | None = None,
        include_shared: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = ["(owner_id = ?" + (" OR owner_id IS NULL)" if include_shared else ")")]
        params: list[Any] = [owner_id]
        if question_types:
            clauses.append(f"question_type IN ({', '.join('?' for _ in question_types)})")
            params.extend(question_types)
        if lifecycles:
            clauses.append(f"lifecycle IN ({', '.join('?' for _ in lifecycles)})")
            params.extend(lifecycles)
        if difficulty:
            clauses.append("difficulty = ?")
            params.append(difficulty)
        if provenance:
            clauses.append("provenance = ?")
            params.append(provenance)
        if job_context_id:
            clauses.append("source_job_context_id = ?")
            params.append(job_context_id)
        if search:
            clauses.append("(LOWER(text) LIKE ? OR LOWER(context_hint) LIKE ?)")
            needle = f"%{search.lower()}%"
            params.extend([needle, needle])
        sql = (
            f"SELECT * FROM questions WHERE {' AND '.join(clauses)} "
            "ORDER BY CASE WHEN owner_id IS NULL THEN 1 ELSE 0 END, position, created_at, "
            "question_id LIMIT ?"
        )
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [_row(r) for r in rows]

    def texts_for_dedup(self, owner_id: str) -> list[tuple[str, str]]:
        """(id, text) of every non-retired question the owner can see."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT question_id, text FROM questions WHERE lifecycle <> 'retired' "
                "AND (owner_id IS NULL OR owner_id = ?)",
                (owner_id,),
            ).fetchall()
        return [(r["question_id"], r["text"]) for r in rows]

    def create(self, owner_id: str, values: dict[str, Any]) -> str:
        question_id = new_id("q")
        now = utcnow()
        qtype = values["question_type"]
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO questions (
                    question_id, owner_id, text, normalized_text, question_type,
                    category_label, difficulty, role_tags_json, skills_json, competencies_json,
                    expected_concepts_json, grounding_json, rubric_ref, context_hint,
                    target_duration_seconds, provenance, lifecycle, source_job_context_id,
                    source_resume_id, generation_model, position, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    question_id,
                    owner_id,
                    values["text"],
                    normalize(values["text"]),
                    qtype,
                    values.get("category_label") or qtype.replace("_", " ").title(),
                    values.get("difficulty"),
                    json.dumps(values.get("role_tags") or []),
                    json.dumps(values.get("skills") or []),
                    json.dumps(values.get("competencies") or DEFAULT_COMPETENCIES.get(qtype, [])),
                    json.dumps(values.get("expected_concepts") or []),
                    json.dumps(values.get("grounding") or []),
                    rubric_ref(qtype),
                    values.get("context_hint") or "",
                    values.get("target_duration_seconds") or 120,
                    values["provenance"],
                    values.get("lifecycle") or "draft",
                    values.get("source_job_context_id"),
                    values.get("source_resume_id"),
                    values.get("generation_model"),
                    now,
                    now,
                ),
            )
        return question_id

    def set_lifecycle(self, owner_id: str, question_id: str, lifecycle: str) -> bool:
        """Only the owner's own rows can change; the shared bank is read-only here."""
        with self.db.connection() as conn:
            cur = conn.execute(
                "UPDATE questions SET lifecycle = ?, updated_at = ? "
                "WHERE question_id = ? AND owner_id = ?",
                (lifecycle, utcnow(), question_id, owner_id),
            )
            return (cur.rowcount or 0) > 0
