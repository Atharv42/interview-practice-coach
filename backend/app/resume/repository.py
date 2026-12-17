"""Persistence for resumes and their provenance-labelled fields (owner-scoped)."""

from __future__ import annotations

import json
from typing import Any

from app.interview.repository import new_id, utcnow
from app.resume.parser import MACHINE_PROVENANCE, USER_PROVENANCE, ParsedField
from app.storage.database import ConnectionAdapter, Database, get_database


def _insert_field(conn: ConnectionAdapter, owner_id: str, resume_id: str, f: ParsedField) -> None:
    conn.execute(
        """
        INSERT INTO resume_fields (
            field_id, resume_id, owner_id, section, field_key, value_json, provenance,
            confidence, position, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_id("fld"),
            resume_id,
            owner_id,
            f.section,
            f.key,
            json.dumps(f.value, separators=(",", ":")),
            f.provenance,
            f.confidence,
            f.position,
            utcnow(),
        ),
    )


class ResumeRepository:
    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    def create(
        self,
        *,
        owner_id: str,
        filename: str,
        file_type: str,
        size_bytes: int,
        sha256: str,
        page_count: int | None,
        status: str,
        error_code: str | None,
        text: str | None,
        truncated: bool,
        parse_method: str,
        warnings: list[str],
        fields: list[ParsedField],
    ) -> str:
        resume_id = new_id("res")
        now = utcnow()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO resumes (
                    resume_id, owner_id, filename, file_type, size_bytes, sha256, page_count,
                    status, error_code, extracted_text, text_truncated, parse_method,
                    warnings_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    resume_id,
                    owner_id,
                    filename[:255],
                    file_type,
                    size_bytes,
                    sha256,
                    page_count,
                    status,
                    error_code,
                    text,
                    1 if truncated else 0,
                    parse_method,
                    json.dumps(warnings),
                    now,
                    now,
                ),
            )
            for f in fields:
                _insert_field(conn, owner_id, resume_id, f)
        return resume_id

    def get(self, owner_id: str, resume_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM resumes WHERE resume_id = ? AND owner_id = ?",
                (resume_id, owner_id),
            ).fetchone()
        return dict(row) if row else None

    def find_by_sha256(self, owner_id: str, sha256: str) -> str | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT resume_id FROM resumes WHERE owner_id = ? AND sha256 = ? "
                "ORDER BY created_at LIMIT 1",
                (owner_id, sha256),
            ).fetchone()
        return row["resume_id"] if row else None

    def list(self, owner_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT resume_id, owner_id, filename, file_type, size_bytes, page_count, status, "
                "error_code, parse_method, created_at, updated_at FROM resumes WHERE owner_id = ? "
                "ORDER BY created_at DESC, resume_id DESC",
                (owner_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def fields(self, owner_id: str, resume_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM resume_fields WHERE resume_id = ? AND owner_id = ? "
                "ORDER BY section, position, field_key",
                (resume_id, owner_id),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["value"] = json.loads(item.pop("value_json") or "{}")
            out.append(item)
        return out

    def replace_machine_fields(
        self,
        owner_id: str,
        resume_id: str,
        fields: list[ParsedField],
        parse_method: str,
        warnings: list[str],
    ) -> int:
        """Re-extraction: replace machine rows only; user rows and tombstones always win.

        Returns how many new machine values were skipped because the candidate already
        edited, verified or removed that field.
        """
        placeholders = ", ".join("?" for _ in MACHINE_PROVENANCE)
        user_placeholders = ", ".join("?" for _ in USER_PROVENANCE)
        skipped = 0
        with self.db.connection() as conn:
            user_keys = {
                (r["section"], r["field_key"])
                for r in conn.execute(
                    "SELECT section, field_key FROM resume_fields WHERE resume_id = ? "
                    f"AND owner_id = ? AND provenance IN ({user_placeholders})",
                    (resume_id, owner_id, *sorted(USER_PROVENANCE)),
                ).fetchall()
            }
            conn.execute(
                "DELETE FROM resume_fields WHERE resume_id = ? AND owner_id = ? "
                f"AND provenance IN ({placeholders})",
                (resume_id, owner_id, *sorted(MACHINE_PROVENANCE)),
            )
            for f in fields:
                if (f.section, f.key) in user_keys:
                    skipped += 1
                    continue
                _insert_field(conn, owner_id, resume_id, f)
            conn.execute(
                "UPDATE resumes SET parse_method = ?, warnings_json = ?, updated_at = ? "
                "WHERE resume_id = ? AND owner_id = ?",
                (parse_method, json.dumps(warnings), utcnow(), resume_id, owner_id),
            )
        return skipped

    def upsert_user_field(
        self,
        conn: ConnectionAdapter,
        owner_id: str,
        resume_id: str,
        section: str,
        key: str,
        value: dict[str, Any],
        provenance: str,
    ) -> None:
        cur = conn.execute(
            "UPDATE resume_fields SET value_json = ?, provenance = ?, confidence = NULL, "
            "updated_at = ? WHERE resume_id = ? AND owner_id = ? AND section = ? "
            "AND field_key = ?",
            (
                json.dumps(value, separators=(",", ":")),
                provenance,
                utcnow(),
                resume_id,
                owner_id,
                section,
                key,
            ),
        )
        if cur.rowcount == 0:
            _insert_field(
                conn,
                owner_id,
                resume_id,
                ParsedField(section, key, value, provenance, 1.0, position=10_000),
            )

    @staticmethod
    def set_provenance(
        conn: ConnectionAdapter, owner_id: str, resume_id: str, section: str, key: str, prov: str
    ) -> int:
        cur = conn.execute(
            "UPDATE resume_fields SET provenance = ?, updated_at = ? WHERE resume_id = ? "
            "AND owner_id = ? AND section = ? AND field_key = ?",
            (prov, utcnow(), resume_id, owner_id, section, key),
        )
        return int(cur.rowcount or 0)

    def touch(self, conn: ConnectionAdapter, owner_id: str, resume_id: str) -> None:
        conn.execute(
            "UPDATE resumes SET updated_at = ? WHERE resume_id = ? AND owner_id = ?",
            (utcnow(), resume_id, owner_id),
        )

    def delete(self, owner_id: str, resume_id: str) -> bool:
        """Delete the resume, its text and fields, and unlink it everywhere it is referenced."""
        with self.db.connection() as conn:
            exists = conn.execute(
                "SELECT 1 FROM resumes WHERE resume_id = ? AND owner_id = ?",
                (resume_id, owner_id),
            ).fetchone()
            if not exists:
                return False
            conn.execute(
                "DELETE FROM resume_fields WHERE resume_id = ? AND owner_id = ?",
                (resume_id, owner_id),
            )
            conn.execute(
                "DELETE FROM resumes WHERE resume_id = ? AND owner_id = ?", (resume_id, owner_id)
            )
            conn.execute(
                "UPDATE interviews SET resume_id = NULL WHERE owner_id = ? AND resume_id = ?",
                (owner_id, resume_id),
            )
            conn.execute(
                "UPDATE questions SET source_resume_id = NULL "
                "WHERE owner_id = ? AND source_resume_id = ?",
                (owner_id, resume_id),
            )
            conn.execute(
                "UPDATE candidate_profiles SET default_resume_id = NULL "
                "WHERE owner_id = ? AND default_resume_id = ?",
                (owner_id, resume_id),
            )
        return True
