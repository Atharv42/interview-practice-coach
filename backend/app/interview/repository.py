"""SQL persistence for interviews, turns, answers, evaluations and jobs.

Every read and write is scoped by ``owner_id``; callers never see another owner's rows.
Interview state changes use optimistic locking on ``interviews.version`` (compare-and-swap).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.storage.database import ConnectionAdapter, Database, get_database


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def is_unique_violation(exc: BaseException | None) -> bool:
    """True for a UNIQUE/PRIMARY KEY violation on SQLite or PostgreSQL.

    The PostgreSQL path wraps driver errors in ``DatabaseConnectionError``, so the cause
    chain is inspected too.
    """
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, sqlite3.IntegrityError) and "UNIQUE" in str(exc).upper():
            return True
        try:
            import psycopg

            if isinstance(exc, psycopg.errors.UniqueViolation):
                return True
        except Exception:  # pragma: no cover - psycopg always installed
            pass
        exc = exc.__cause__
        seen += 1
    return False


class VersionConflictError(Exception):
    """The interview changed since the caller read it (optimistic lock failed)."""


@dataclass(frozen=True)
class InterviewRow:
    interview_id: str
    owner_id: str
    status: str
    mode: str
    role_title: str
    interview_type: str
    difficulty: str | None
    planned_question_count: int
    current_turn_index: int
    version: int
    plan: list[dict[str, Any]]
    created_at: str
    updated_at: str
    started_at: str | None
    ended_at: str | None
    job_context_id: str | None = None
    resume_id: str | None = None
    orchestration: dict[str, Any] | None = None


def _interview(row: Any) -> InterviewRow:
    return InterviewRow(
        interview_id=row["interview_id"],
        owner_id=row["owner_id"],
        status=row["status"],
        mode=row["mode"],
        role_title=row["role_title"],
        interview_type=row["interview_type"],
        difficulty=row["difficulty"],
        planned_question_count=int(row["planned_question_count"]),
        current_turn_index=int(row["current_turn_index"]),
        version=int(row["version"]),
        plan=json.loads(row["plan_json"] or "[]"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        job_context_id=row["job_context_id"],
        resume_id=row["resume_id"],
        orchestration=json.loads(row["orchestration_json"] or "{}") or None,
    )


class InterviewRepository:
    """Data access for the interview aggregate."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    # ------------------------------------------------------------------ interviews
    def create_interview(
        self,
        *,
        owner_id: str,
        role_title: str,
        interview_type: str,
        difficulty: str | None,
        mode: str,
        plan: list[dict[str, Any]],
        job_context_id: str | None = None,
        resume_id: str | None = None,
        orchestration: dict[str, Any] | None = None,
    ) -> InterviewRow:
        now = utcnow()
        interview_id = new_id("int")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO interviews (
                    interview_id, owner_id, status, mode, role_title, interview_type, difficulty,
                    planned_question_count, current_turn_index, version, plan_json,
                    created_at, updated_at, job_context_id, resume_id, orchestration_json
                ) VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, -1, 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    interview_id,
                    owner_id,
                    mode,
                    role_title,
                    interview_type,
                    difficulty,
                    len(plan),
                    json.dumps(plan, separators=(",", ":")),
                    now,
                    now,
                    job_context_id,
                    resume_id,
                    json.dumps(orchestration or {}, separators=(",", ":")),
                ),
            )
        found = self.get_interview(owner_id, interview_id)
        assert found is not None
        return found

    def get_interview(self, owner_id: str, interview_id: str) -> InterviewRow | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM interviews WHERE interview_id = ? AND owner_id = ?",
                (interview_id, owner_id),
            ).fetchone()
        return _interview(row) if row else None

    def list_interviews(
        self, owner_id: str, limit: int = 50, offset: int = 0
    ) -> tuple[list[InterviewRow], int]:
        with self.db.connection() as conn:
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM interviews WHERE owner_id = ?", (owner_id,)
            ).fetchone()["n"]
            rows = conn.execute(
                "SELECT * FROM interviews WHERE owner_id = ? "
                "ORDER BY created_at DESC, interview_id DESC LIMIT ? OFFSET ?",
                (owner_id, limit, offset),
            ).fetchall()
        return [_interview(r) for r in rows], int(total)

    def delete_interview(self, owner_id: str, interview_id: str) -> bool:
        """Delete an interview and everything under it (explicit, not relying on FK cascade)."""
        with self.db.connection() as conn:
            exists = conn.execute(
                "SELECT 1 FROM interviews WHERE interview_id = ? AND owner_id = ?",
                (interview_id, owner_id),
            ).fetchone()
            if not exists:
                return False
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', updated_at = ? "
                "WHERE owner_id = ? AND status IN ('pending', 'running') AND payload_json LIKE ?",
                (utcnow(), owner_id, f'%"interview_id":"{interview_id}"%'),
            )
            conn.execute("DELETE FROM interview_decisions WHERE interview_id = ?", (interview_id,))
            conn.execute("DELETE FROM evaluations WHERE interview_id = ?", (interview_id,))
            # Voice recordings (answers and unused takes) live in sessions: delete them too.
            conn.execute(
                "DELETE FROM sessions WHERE owner_id = ? AND (session_id IN "
                "(SELECT session_id FROM answers WHERE interview_id = ? "
                "AND session_id IS NOT NULL) OR notes LIKE ?)",
                (owner_id, interview_id, self.voice_marker(interview_id, "%")),
            )
            conn.execute("DELETE FROM answers WHERE interview_id = ?", (interview_id,))
            conn.execute(
                "DELETE FROM presentation_consents WHERE owner_id = ? AND interview_id = ?",
                (owner_id, interview_id),
            )
            conn.execute("DELETE FROM interview_turns WHERE interview_id = ?", (interview_id,))
            conn.execute("DELETE FROM interviews WHERE interview_id = ?", (interview_id,))
        return True

    @staticmethod
    def cas_update(
        conn: ConnectionAdapter,
        interview: InterviewRow,
        **fields: Any,
    ) -> int:
        """Compare-and-swap update guarded by ``version``. Returns the new version."""
        fields["updated_at"] = utcnow()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        params = (*fields.values(), interview.interview_id, interview.owner_id, interview.version)
        cur = conn.execute(
            f"UPDATE interviews SET {assignments}, version = version + 1 "
            "WHERE interview_id = ? AND owner_id = ? AND version = ?",
            params,
        )
        if cur.rowcount != 1:
            raise VersionConflictError(interview.interview_id)
        return interview.version + 1

    # ------------------------------------------------------------------ turns
    @staticmethod
    def insert_turn(
        conn: ConnectionAdapter,
        interview: InterviewRow,
        turn_index: int,
        item: dict[str, Any],
        *,
        turn_kind: str = "question",
        parent_turn_id: str | None = None,
        plan_index: int | None = None,
    ) -> str:
        turn_id = new_id("turn")
        conn.execute(
            """
            INSERT INTO interview_turns (
                turn_id, interview_id, owner_id, turn_index, status, question_id, question_text,
                question_category, difficulty, provenance, asked_at, turn_kind, parent_turn_id,
                plan_index
            ) VALUES (?, ?, ?, ?, 'asked', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                turn_id,
                interview.interview_id,
                interview.owner_id,
                turn_index,
                item.get("question_id"),
                item["question_text"],
                item.get("category"),
                item.get("difficulty"),
                item.get("provenance", "approved_bank"),
                utcnow(),
                turn_kind,
                parent_turn_id,
                turn_index if plan_index is None else plan_index,
            ),
        )
        return turn_id

    def list_turns(self, owner_id: str, interview_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM interview_turns WHERE interview_id = ? AND owner_id = ? "
                "ORDER BY turn_index",
                (interview_id, owner_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_turn(self, owner_id: str, interview_id: str, turn_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM interview_turns WHERE turn_id = ? AND interview_id = ? "
                "AND owner_id = ?",
                (turn_id, interview_id, owner_id),
            ).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------------ decisions
    @staticmethod
    def insert_decision(
        conn: ConnectionAdapter,
        interview: InterviewRow,
        *,
        actor: str,
        action: str,
        reason_code: str,
        reason: str,
        from_turn_id: str | None = None,
        to_turn_id: str | None = None,
        signals: dict[str, Any] | None = None,
        request_text: str | None = None,
        response_text: str | None = None,
    ) -> str:
        """Append to the decision log. ``sequence`` is unique per interview; callers hold the
        interview's version lock in the same transaction, so there is no race."""
        decision_id = new_id("dec")
        row = conn.execute(
            "SELECT COALESCE(MAX(sequence), 0) AS n FROM interview_decisions "
            "WHERE interview_id = ?",
            (interview.interview_id,),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO interview_decisions (
                decision_id, interview_id, owner_id, sequence, actor, action, reason_code,
                reason, from_turn_id, to_turn_id, signals_json, request_text, response_text,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision_id,
                interview.interview_id,
                interview.owner_id,
                int(row["n"]) + 1,
                actor,
                action,
                reason_code,
                reason,
                from_turn_id,
                to_turn_id,
                json.dumps(signals or {}, separators=(",", ":"), sort_keys=True),
                request_text,
                response_text,
                utcnow(),
            ),
        )
        return decision_id

    def list_decisions(self, owner_id: str, interview_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM interview_decisions WHERE interview_id = ? AND owner_id = ? "
                "ORDER BY sequence",
                (interview_id, owner_id),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["signals"] = json.loads(item.pop("signals_json") or "{}")
            out.append(item)
        return out

    # ------------------------------------------------------------------ voice recordings
    @staticmethod
    def voice_marker(interview_id: str, turn_id: str) -> str:
        """Notes value tying a voice recording (sessions row) to one interview question."""
        return f"Interview voice answer ({interview_id}/{turn_id})"

    def voice_transcript(
        self, owner_id: str, session_id: str, interview_id: str, turn_id: str
    ) -> str | None:
        """Transcript of the owner's recording for this question, or None if not found."""
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT a.transcript AS transcript FROM sessions s "
                "JOIN audio_metrics a ON a.session_id = s.session_id "
                "WHERE s.session_id = ? AND s.owner_id = ? AND s.notes = ?",
                (session_id, owner_id, self.voice_marker(interview_id, turn_id)),
            ).fetchone()
        return (row["transcript"] or "") if row else None

    def delete_unused_voice_takes(
        self, owner_id: str, interview_id: str, turn_id: str | None = None
    ) -> int:
        """Delete recordings of this question (or interview) that never became an answer."""
        pattern = (
            self.voice_marker(interview_id, turn_id)
            if turn_id
            else self.voice_marker(interview_id, "%")
        )
        with self.db.connection() as conn:
            cur = conn.execute(
                "DELETE FROM sessions WHERE owner_id = ? AND notes LIKE ? AND session_id NOT IN "
                "(SELECT session_id FROM answers WHERE session_id IS NOT NULL)",
                (owner_id, pattern),
            )
            return cur.rowcount

    def session_in_use(self, session_id: str) -> bool:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM answers WHERE session_id = ?", (session_id,)
            ).fetchone()
        return row is not None

    def voice_details(self, owner_id: str, session_ids: list[str]) -> dict[str, tuple[Any, Any]]:
        """(communication AudioMetrics, presentation assessment) of voice answers by session_id."""
        if not session_ids:
            return {}
        from app.storage.session_repository import SessionRepository

        sessions = SessionRepository(db=self.db)
        out: dict[str, tuple[Any, Any]] = {}
        for sid in session_ids:
            detail = sessions.get_session(sid, owner_id=owner_id)
            if detail is None:
                continue
            communication = (
                detail.audio_metrics.model_copy(update={"pauses": []})
                if detail.audio_metrics is not None
                else None
            )
            out[sid] = (communication, detail.presentation)
        return out

    # ------------------------------------------------------------------ answers
    def get_answer_by_key(self, owner_id: str, idempotency_key: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM answers WHERE owner_id = ? AND idempotency_key = ?",
                (owner_id, idempotency_key),
            ).fetchone()
        return dict(row) if row else None

    def answers_for_interview(self, owner_id: str, interview_id: str) -> dict[str, dict]:
        """Map turn_id -> answer row."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM answers WHERE interview_id = ? AND owner_id = ?",
                (interview_id, owner_id),
            ).fetchall()
        return {r["turn_id"]: dict(r) for r in rows}

    def get_answer(self, owner_id: str, answer_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM answers WHERE answer_id = ? AND owner_id = ?",
                (answer_id, owner_id),
            ).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------------ evaluations
    @staticmethod
    def insert_evaluation(conn: ConnectionAdapter, *, answer: dict[str, Any], version: int) -> str:
        evaluation_id = new_id("eval")
        now = utcnow()
        conn.execute(
            """
            INSERT INTO evaluations (
                evaluation_id, answer_id, interview_id, owner_id, version, status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                evaluation_id,
                answer["answer_id"],
                answer["interview_id"],
                answer["owner_id"],
                version,
                now,
                now,
            ),
        )
        return evaluation_id

    def latest_evaluations(self, owner_id: str, interview_id: str) -> dict[str, dict]:
        """Map answer_id -> latest evaluation version row."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM evaluations WHERE interview_id = ? AND owner_id = ? "
                "ORDER BY version",
                (interview_id, owner_id),
            ).fetchall()
        latest: dict[str, dict] = {}
        for r in rows:
            latest[r["answer_id"]] = dict(r)
        return latest

    def latest_evaluation_for_answer(self, owner_id: str, answer_id: str) -> dict | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM evaluations WHERE answer_id = ? AND owner_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (answer_id, owner_id),
            ).fetchone()
        return dict(row) if row else None

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        """Internal (job runner) lookup; not owner-scoped because jobs carry the owner."""
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM evaluations WHERE evaluation_id = ?", (evaluation_id,)
            ).fetchone()
        return dict(row) if row else None

    def set_evaluation_status(self, evaluation_id: str, status: str, **fields: Any) -> None:
        fields["status"] = status
        fields["updated_at"] = utcnow()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self.db.connection() as conn:
            conn.execute(
                f"UPDATE evaluations SET {assignments} WHERE evaluation_id = ?",
                (*fields.values(), evaluation_id),
            )


class JobRepository:
    """DB-backed job queue for a single in-process worker (Render Free: one Uvicorn worker)."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_database()

    @staticmethod
    def enqueue(
        conn: ConnectionAdapter,
        *,
        job_type: str,
        owner_id: str | None,
        payload: dict[str, Any],
        max_attempts: int = 3,
    ) -> str:
        job_id = new_id("job")
        now = utcnow()
        conn.execute(
            """
            INSERT INTO jobs (
                job_id, job_type, status, owner_id, payload_json, attempts, max_attempts,
                run_after, created_at, updated_at
            ) VALUES (?, ?, 'pending', ?, ?, 0, ?, ?, ?, ?)
            """,
            (
                job_id,
                job_type,
                owner_id,
                json.dumps(payload, separators=(",", ":"), sort_keys=True),
                max_attempts,
                now,
                now,
                now,
            ),
        )
        return job_id

    def due_job_ids(self, limit: int = 10) -> list[str]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT job_id FROM jobs WHERE status = 'pending' AND run_after <= ? "
                "ORDER BY run_after, created_at LIMIT ?",
                (utcnow(), limit),
            ).fetchall()
        return [r["job_id"] for r in rows]

    def claim(self, job_id: str) -> dict[str, Any] | None:
        """Atomically move a pending job to running. None if another worker got it first."""
        now = utcnow()
        with self.db.connection() as conn:
            cur = conn.execute(
                "UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_at = ?, "
                "updated_at = ? WHERE job_id = ? AND status = 'pending'",
                (now, now, job_id),
            )
            if cur.rowcount != 1:
                return None
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        job = dict(row)
        job["payload"] = json.loads(job.pop("payload_json") or "{}")
        return job

    def mark_succeeded(self, job_id: str) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'succeeded', last_error = NULL, updated_at = ? "
                "WHERE job_id = ?",
                (utcnow(), job_id),
            )

    def mark_failed(self, job: dict[str, Any], error_code: str, retry_in_seconds: float) -> bool:
        """Record a failed attempt. Returns True if the job will be retried."""
        will_retry = int(job["attempts"]) < int(job["max_attempts"])
        now = datetime.now(UTC)
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE jobs SET status = ?, last_error = ?, run_after = ?, locked_at = NULL, "
                "updated_at = ? WHERE job_id = ?",
                (
                    "pending" if will_retry else "failed",
                    error_code[:200],
                    (now + timedelta(seconds=retry_in_seconds)).isoformat(),
                    now.isoformat(),
                    job["job_id"],
                ),
            )
        return will_retry

    def requeue_stale_running(self, older_than_seconds: float = 300) -> int:
        """Return jobs stuck in ``running`` (e.g. after a restart) to ``pending``."""
        cutoff = (datetime.now(UTC) - timedelta(seconds=older_than_seconds)).isoformat()
        with self.db.connection() as conn:
            cur = conn.execute(
                "UPDATE jobs SET status = 'pending', locked_at = NULL, updated_at = ? "
                "WHERE status = 'running' AND (locked_at IS NULL OR locked_at < ?)",
                (utcnow(), cutoff),
            )
            return int(cur.rowcount or 0)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None
