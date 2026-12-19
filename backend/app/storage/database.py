"""Database persistence engine supporting local SQLite and Neon PostgreSQL."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

logger = logging.getLogger(__name__)

DEFAULT_DB_FILENAME = "practice_coach.db"
CURRENT_SCHEMA_VERSION = 10

SQLITE_SCHEMA_V1 = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT 'local',
    title TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    duration_seconds REAL NOT NULL DEFAULT 0.0,
    language TEXT NOT NULL DEFAULT 'en'
);

CREATE TABLE IF NOT EXISTS audio_metrics (
    session_id TEXT PRIMARY KEY,
    has_metrics INTEGER NOT NULL DEFAULT 1,
    transcript TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'en',
    language_probability REAL NOT NULL DEFAULT 1.0,
    total_duration_seconds REAL NOT NULL DEFAULT 0.0,
    speaking_duration_seconds REAL NOT NULL DEFAULT 0.0,
    total_words INTEGER NOT NULL DEFAULT 0,
    words_per_minute REAL NOT NULL DEFAULT 0.0,
    articulation_rate_wpm REAL NOT NULL DEFAULT 0.0,
    filler_words_count INTEGER NOT NULL DEFAULT 0,
    filler_words_ratio REAL NOT NULL DEFAULT 0.0,
    filler_words_breakdown_json TEXT NOT NULL DEFAULT '{}',
    pause_count INTEGER NOT NULL DEFAULT 0,
    total_pause_duration_seconds REAL NOT NULL DEFAULT 0.0,
    average_pause_duration_seconds REAL NOT NULL DEFAULT 0.0,
    longest_pause_duration_seconds REAL NOT NULL DEFAULT 0.0,
    pause_threshold_seconds REAL NOT NULL DEFAULT 0.5,
    pauses_json TEXT NOT NULL DEFAULT '[]',
    segments_json TEXT NOT NULL DEFAULT '[]',
    words_json TEXT NOT NULL DEFAULT '[]',
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS visual_metrics (
    session_id TEXT PRIMARY KEY,
    total_duration_seconds REAL NOT NULL DEFAULT 0.0,
    frames_analyzed INTEGER NOT NULL DEFAULT 0,
    face_detected_ratio REAL NOT NULL DEFAULT 0.0,
    centered_gaze_ratio REAL NOT NULL DEFAULT 0.0,
    gaze_distribution_json TEXT NOT NULL DEFAULT '{}',
    head_stability_score REAL NOT NULL DEFAULT 0.0,
    head_movement_variance REAL NOT NULL DEFAULT 0.0,
    hands_visible_ratio REAL NOT NULL DEFAULT 0.0,
    hand_gestures_per_minute REAL NOT NULL DEFAULT 0.0,
    tracking_notes_json TEXT NOT NULL DEFAULT '[]',
    ethical_disclaimer TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS session_feature_vectors (
    session_id TEXT PRIMARY KEY,
    session_index INTEGER NOT NULL DEFAULT 0,
    timestamp_iso TEXT,
    has_audio INTEGER NOT NULL DEFAULT 0,
    has_visual INTEGER NOT NULL DEFAULT 0,
    words_per_minute REAL NOT NULL DEFAULT 0.0,
    articulation_rate_wpm REAL NOT NULL DEFAULT 0.0,
    filler_words_ratio REAL NOT NULL DEFAULT 0.0,
    average_pause_duration_seconds REAL NOT NULL DEFAULT 0.0,
    pause_frequency_per_minute REAL NOT NULL DEFAULT 0.0,
    centered_gaze_ratio REAL NOT NULL DEFAULT 0.0,
    head_stability_score REAL NOT NULL DEFAULT 0.0,
    hand_gestures_per_minute REAL NOT NULL DEFAULT 0.0,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_created_at ON sessions(created_at);
"""

POSTGRES_SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL DEFAULT 'local',
        title TEXT,
        notes TEXT,
        created_at TEXT NOT NULL,
        duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        language TEXT NOT NULL DEFAULT 'en'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audio_metrics (
        session_id TEXT PRIMARY KEY,
        has_metrics INTEGER NOT NULL DEFAULT 1,
        transcript TEXT NOT NULL DEFAULT '',
        language TEXT NOT NULL DEFAULT 'en',
        language_probability DOUBLE PRECISION NOT NULL DEFAULT 1.0,
        total_duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        speaking_duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        total_words INTEGER NOT NULL DEFAULT 0,
        words_per_minute DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        articulation_rate_wpm DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        filler_words_count INTEGER NOT NULL DEFAULT 0,
        filler_words_ratio DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        filler_words_breakdown_json TEXT NOT NULL DEFAULT '{}',
        pause_count INTEGER NOT NULL DEFAULT 0,
        total_pause_duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        average_pause_duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        longest_pause_duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        pause_threshold_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.5,
        pauses_json TEXT NOT NULL DEFAULT '[]',
        segments_json TEXT NOT NULL DEFAULT '[]',
        words_json TEXT NOT NULL DEFAULT '[]',
        FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS visual_metrics (
        session_id TEXT PRIMARY KEY,
        total_duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        frames_analyzed INTEGER NOT NULL DEFAULT 0,
        face_detected_ratio DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        centered_gaze_ratio DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        gaze_distribution_json TEXT NOT NULL DEFAULT '{}',
        head_stability_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        head_movement_variance DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        hands_visible_ratio DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        hand_gestures_per_minute DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        tracking_notes_json TEXT NOT NULL DEFAULT '[]',
        ethical_disclaimer TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS session_feature_vectors (
        session_id TEXT PRIMARY KEY,
        session_index INTEGER NOT NULL DEFAULT 0,
        timestamp_iso TEXT,
        has_audio INTEGER NOT NULL DEFAULT 0,
        has_visual INTEGER NOT NULL DEFAULT 0,
        words_per_minute DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        articulation_rate_wpm DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        filler_words_ratio DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        average_pause_duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        pause_frequency_per_minute DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        centered_gaze_ratio DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        head_stability_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        hand_gestures_per_minute DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id TEXT PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_created_at ON sessions(created_at)",
]


class DatabaseConnectionError(RuntimeError):
    """Raised when the configured database cannot be reached or initialized."""


def is_postgres_url(db_target: str) -> bool:
    """Return True if the connection target is a PostgreSQL DSN."""
    lower = db_target.strip().lower()
    return lower.startswith(("postgresql://", "postgres://", "postgresql+psycopg://"))


def normalize_postgres_dsn(raw_url: str) -> str:
    """Normalize postgres:// or sqlalchemy DSNs for psycopg3 and ensure Neon SSL defaults."""
    url = raw_url.strip()
    if url.startswith("postgresql+psycopg://"):
        url = "postgresql://" + url[len("postgresql+psycopg://") :]
    elif url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query = parsed.query
    if host and host not in {"localhost", "127.0.0.1", "::1"} and "sslmode=" not in query:
        query = f"{query}&sslmode=require" if query else "sslmode=require"
        url = urlunparse(parsed._replace(query=query))
    return url


def mask_dsn(dsn: str) -> str:
    """Redact credentials in a PostgreSQL connection string for safe logging."""
    if not is_postgres_url(dsn):
        return dsn
    parsed = urlparse(normalize_postgres_dsn(dsn))
    if parsed.password:
        netloc = parsed.netloc.replace(f":{parsed.password}@", ":***@")
        return urlunparse(parsed._replace(netloc=netloc))
    return dsn


def resolve_db_path() -> str:
    """Resolve database URL or SQLite path from DATABASE_URL / PRACTICE_COACH_DB_PATH."""
    base_dir = Path(__file__).resolve().parent.parent.parent
    env_path = os.getenv("DATABASE_URL") or os.getenv("PRACTICE_COACH_DB_PATH")
    if env_path:
        path_str = env_path.strip()
        if is_postgres_url(path_str):
            return normalize_postgres_dsn(path_str)

        if path_str.startswith("sqlite:///"):
            path_str = path_str[len("sqlite:///") :]
        elif path_str.startswith("sqlite://"):
            path_str = path_str[len("sqlite://") :]

        if path_str == ":memory:" or path_str.startswith("file:mem"):
            return path_str
        if not os.path.isabs(path_str):
            return str((base_dir / path_str).resolve())
        return path_str

    return str((base_dir / DEFAULT_DB_FILENAME).resolve())


def adapt_sql_placeholders(sql: str, is_postgres: bool) -> str:
    """Translate '?' positional bind placeholders to '%s' for psycopg."""
    if not is_postgres:
        return sql
    return sql.replace("?", "%s")


class ConnectionAdapter:
    """Uniform DB connection interface wrapping sqlite3 or psycopg connections."""

    def __init__(self, raw_conn: Any, is_postgres: bool) -> None:
        self._conn = raw_conn
        self.is_postgres = is_postgres

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()):
        """Execute a parameterized query with automatic dialect placeholder adaptation."""
        adapted = adapt_sql_placeholders(sql, self.is_postgres)
        return self._conn.execute(adapted, params)

    def executescript(self, script: str) -> None:
        """Execute multi-statement DDL scripts cleanly on SQLite or PostgreSQL."""
        if not self.is_postgres:
            self._conn.executescript(script)
            return
        for stmt in script.split(";"):
            cleaned = stmt.strip()
            if cleaned:
                self._conn.execute(cleaned)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()


class Database:
    """Manages SQLite and Neon PostgreSQL connections, pooling, initialization, and migrations."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or resolve_db_path()
        self.is_postgres = is_postgres_url(self.db_path)
        self._is_memory = (not self.is_postgres) and (
            self.db_path == ":memory:" or self.db_path.startswith("file:mem")
        )
        self._memory_conn: sqlite3.Connection | None = None
        self._pg_pool: Any = None
        self._lock = threading.Lock()
        self._schema_initialized = False

        if self.is_postgres:
            self.db_path = normalize_postgres_dsn(self.db_path)
            self._init_pg_pool()
            try:
                self._init_db()
            except Exception as exc:
                logger.warning(
                    "Initial PostgreSQL connection/migration deferred (%s): %s",
                    mask_dsn(self.db_path),
                    type(exc).__name__,
                )
        elif not self._is_memory:
            db_dir = os.path.dirname(os.path.abspath(self.db_path))
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
            self._init_db()
        else:
            self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._memory_conn.row_factory = sqlite3.Row
            self._memory_conn.execute("PRAGMA foreign_keys = ON;")
            self._init_db()

    def _init_pg_pool(self) -> None:
        """Initialize lazy psycopg connection pool tuned for Neon Serverless PostgreSQL."""
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        min_size = max(0, int(os.getenv("DB_POOL_MIN_SIZE", "0")))
        max_size = max(1, int(os.getenv("DB_POOL_MAX_SIZE", "5")))
        connect_timeout = max(1, int(os.getenv("DB_CONNECT_TIMEOUT", "10")))

        self._pg_pool = ConnectionPool(
            conninfo=self.db_path,
            min_size=min_size,
            max_size=max_size,
            timeout=15.0,
            max_idle=240.0,
            check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "connect_timeout": connect_timeout},
            open=True,
        )

    def _ensure_pg_schema(self, conn: ConnectionAdapter) -> None:
        """Create PostgreSQL tables and run additive migrations."""
        for stmt in POSTGRES_SCHEMA_STATEMENTS:
            conn.execute(stmt)
        self._apply_migrations(conn)
        self._schema_initialized = True

    def _init_db(self) -> None:
        """Create database tables, apply pragmas, and execute schema migrations."""
        if self.is_postgres:
            with self.connection(ensure_schema=False) as conn:
                self._ensure_pg_schema(conn)
            return

        with self.connection(ensure_schema=False) as conn:
            if not self._is_memory:
                try:
                    conn.execute("PRAGMA journal_mode = WAL;")
                    conn.execute("PRAGMA synchronous = NORMAL;")
                except sqlite3.Error:
                    pass
            conn.executescript(SQLITE_SCHEMA_V1)
            self._apply_migrations(conn)
            self._schema_initialized = True

    def _apply_migrations(self, conn: ConnectionAdapter) -> None:
        """Apply registered schema migrations in version order, recording each one.

        Every migration in ``MIGRATIONS`` must be idempotent and additive so that it is safe
        on fresh databases (where the base DDL already created current tables) and on older
        databases being upgraded. Each version is recorded in ``schema_migrations`` once.
        """
        for version, migrate in MIGRATIONS:
            migrate(self, conn)
            already = conn.execute(
                "SELECT version FROM schema_migrations WHERE version = ?",
                (version,),
            ).fetchone()
            if already is None:
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, datetime.now(UTC).isoformat()),
                )

    def _migration_v1_base(self, conn: ConnectionAdapter) -> None:
        """Migration 1: base tables (created by the dialect base DDL)."""

    def _has_column(self, conn: ConnectionAdapter, table: str, column: str) -> bool:
        """Return True if ``table`` already has ``column`` (SQLite or PostgreSQL)."""
        if self.is_postgres:
            row = conn.execute(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = ? AND column_name = ?
                """,
                (table, column),
            ).fetchone()
            return row is not None
        cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return any(c["name"] == column for c in cols)

    def _migration_v2_owner_isolation(self, conn: ConnectionAdapter) -> None:
        """Migration 2: add sessions.owner_id to v1 databases and the owner/created index."""
        if not self._has_column(conn, "sessions", "owner_id"):
            conn.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_owner_created "
            "ON sessions(owner_id, created_at)"
        )

    def _migration_v3_auth_hardening(self, conn: ConnectionAdapter) -> None:
        """Migration 3: user role/status/token_version columns and the audit_log table."""
        user_columns = {
            "role": "TEXT NOT NULL DEFAULT 'candidate'",
            "status": "TEXT NOT NULL DEFAULT 'active'",
            "token_version": "INTEGER NOT NULL DEFAULT 0",
        }
        for column, ddl in user_columns.items():
            if not self._has_column(conn, "users", column):
                conn.execute(f"ALTER TABLE users ADD COLUMN {column} {ddl}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                audit_id TEXT PRIMARY KEY,
                actor_id TEXT NOT NULL,
                action TEXT NOT NULL,
                target_type TEXT,
                target_id TEXT,
                detail_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log(created_at)")

    def _migration_v4_llm_usage(self, conn: ConnectionAdapter) -> None:
        """Migration 4: llm_usage metering table (metadata only; no prompts or responses)."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_usage (
                usage_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                purpose TEXT NOT NULL,
                outcome TEXT NOT NULL,
                error_type TEXT,
                status_code INTEGER,
                input_tokens INTEGER,
                output_tokens INTEGER,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                owner_id TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_usage_created ON llm_usage(created_at)")

    def _migration_v5_interview_core(self, conn: ConnectionAdapter) -> None:
        """Migration 5: interview domain tables (interviews, turns, answers, evaluations, jobs)."""
        statements = [
            """
            CREATE TABLE IF NOT EXISTS interviews (
                interview_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                mode TEXT NOT NULL DEFAULT 'text',
                role_title TEXT NOT NULL,
                interview_type TEXT NOT NULL,
                difficulty TEXT,
                planned_question_count INTEGER NOT NULL,
                current_turn_index INTEGER NOT NULL DEFAULT -1,
                version INTEGER NOT NULL DEFAULT 0,
                plan_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                ended_at TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_interviews_owner_created "
            "ON interviews(owner_id, created_at)",
            """
            CREATE TABLE IF NOT EXISTS interview_turns (
                turn_id TEXT PRIMARY KEY,
                interview_id TEXT NOT NULL REFERENCES interviews(interview_id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL,
                turn_index INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'asked',
                question_id TEXT,
                question_text TEXT NOT NULL,
                question_category TEXT,
                difficulty TEXT,
                provenance TEXT NOT NULL,
                asked_at TEXT NOT NULL,
                answered_at TEXT,
                UNIQUE (interview_id, turn_index)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS answers (
                answer_id TEXT PRIMARY KEY,
                interview_id TEXT NOT NULL REFERENCES interviews(interview_id) ON DELETE CASCADE,
                turn_id TEXT NOT NULL UNIQUE REFERENCES interview_turns(turn_id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                input_mode TEXT NOT NULL DEFAULT 'text',
                answer_text TEXT NOT NULL,
                word_count INTEGER NOT NULL DEFAULT 0,
                session_id TEXT,
                created_at TEXT NOT NULL,
                UNIQUE (owner_id, idempotency_key)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS evaluations (
                evaluation_id TEXT PRIMARY KEY,
                answer_id TEXT NOT NULL REFERENCES answers(answer_id) ON DELETE CASCADE,
                interview_id TEXT NOT NULL REFERENCES interviews(interview_id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                evaluator TEXT,
                rubric_version TEXT,
                provider TEXT,
                model TEXT,
                result_json TEXT,
                error_code TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (answer_id, version)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_evaluations_interview ON evaluations(interview_id)",
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                job_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                owner_id TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                last_error TEXT,
                run_after TEXT NOT NULL,
                locked_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_jobs_status_run_after ON jobs(status, run_after)",
        ]
        for statement in statements:
            conn.execute(statement)

    def _migration_v6_job_context_resume(self, conn: ConnectionAdapter) -> None:
        """Migration 6: job contexts, resumes (text only, no file), resume fields, profiles."""
        statements = [
            """
            CREATE TABLE IF NOT EXISTS job_contexts (
                job_context_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                role_title TEXT NOT NULL,
                company_name TEXT,
                seniority TEXT,
                jd_text TEXT,
                company_notes TEXT,
                parsed_json TEXT NOT NULL DEFAULT '{}',
                parse_method TEXT NOT NULL DEFAULT 'none',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_job_contexts_owner "
            "ON job_contexts(owner_id, created_at)",
            """
            CREATE TABLE IF NOT EXISTS resumes (
                resume_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                file_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                page_count INTEGER,
                status TEXT NOT NULL,
                error_code TEXT,
                extracted_text TEXT,
                text_truncated INTEGER NOT NULL DEFAULT 0,
                parse_method TEXT NOT NULL DEFAULT 'deterministic',
                warnings_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_resumes_owner ON resumes(owner_id, created_at)",
            """
            CREATE TABLE IF NOT EXISTS resume_fields (
                field_id TEXT PRIMARY KEY,
                resume_id TEXT NOT NULL REFERENCES resumes(resume_id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL,
                section TEXT NOT NULL,
                field_key TEXT NOT NULL,
                value_json TEXT NOT NULL,
                provenance TEXT NOT NULL,
                confidence REAL,
                position INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE (resume_id, section, field_key)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS candidate_profiles (
                owner_id TEXT PRIMARY KEY,
                display_name TEXT,
                target_role TEXT,
                years_experience REAL,
                skills_json TEXT NOT NULL DEFAULT '[]',
                default_resume_id TEXT,
                default_job_context_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
        ]
        for statement in statements:
            conn.execute(statement)
        for column in ("job_context_id", "resume_id"):
            if not self._has_column(conn, "interviews", column):
                conn.execute(f"ALTER TABLE interviews ADD COLUMN {column} TEXT")

    def _migration_v7_question_bank(self, conn: ConnectionAdapter) -> None:
        """Migration 7: DB-backed question bank seeded from the curated v1 questions."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS questions (
                question_id TEXT PRIMARY KEY,
                owner_id TEXT,
                text TEXT NOT NULL,
                normalized_text TEXT NOT NULL,
                question_type TEXT NOT NULL,
                category_label TEXT,
                difficulty TEXT,
                role_tags_json TEXT NOT NULL DEFAULT '[]',
                skills_json TEXT NOT NULL DEFAULT '[]',
                competencies_json TEXT NOT NULL DEFAULT '[]',
                expected_concepts_json TEXT NOT NULL DEFAULT '[]',
                grounding_json TEXT NOT NULL DEFAULT '[]',
                rubric_ref TEXT,
                context_hint TEXT NOT NULL DEFAULT '',
                target_duration_seconds INTEGER NOT NULL DEFAULT 120,
                provenance TEXT NOT NULL,
                lifecycle TEXT NOT NULL DEFAULT 'draft',
                source_job_context_id TEXT,
                source_resume_id TEXT,
                generation_model TEXT,
                position INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_questions_owner_lifecycle "
            "ON questions(owner_id, lifecycle, question_type)"
        )
        from app.questions.repository import seed_approved_bank

        seed_approved_bank(conn)

    def _migration_v8_orchestrator(self, conn: ConnectionAdapter) -> None:
        """Migration 8: adaptive orchestrator (turn kinds, decision log, orchestration state)."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interview_decisions (
                decision_id TEXT PRIMARY KEY,
                interview_id TEXT NOT NULL REFERENCES interviews(interview_id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                reason TEXT NOT NULL,
                from_turn_id TEXT,
                to_turn_id TEXT,
                signals_json TEXT NOT NULL DEFAULT '{}',
                request_text TEXT,
                response_text TEXT,
                created_at TEXT NOT NULL,
                UNIQUE (interview_id, sequence)
            )
            """
        )
        turn_columns = (
            ("turn_kind", "TEXT NOT NULL DEFAULT 'question'"),
            ("parent_turn_id", "TEXT"),
            ("plan_index", "INTEGER"),
        )
        for column, ddl in turn_columns:
            if not self._has_column(conn, "interview_turns", column):
                conn.execute(f"ALTER TABLE interview_turns ADD COLUMN {column} {ddl}")
        if not self._has_column(conn, "interviews", "orchestration_json"):
            conn.execute(
                "ALTER TABLE interviews ADD COLUMN orchestration_json TEXT NOT NULL DEFAULT '{}'"
            )

    def _migration_v9_voice_communication(self, conn: ConnectionAdapter) -> None:
        """Migration 9: communication metrics detail and transcript corrections (WP8)."""
        if not self._has_column(conn, "audio_metrics", "communication_json"):
            conn.execute(
                "ALTER TABLE audio_metrics ADD COLUMN communication_json TEXT NOT NULL DEFAULT '{}'"
            )
        if not self._has_column(conn, "answers", "transcript_edited"):
            conn.execute(
                "ALTER TABLE answers ADD COLUMN transcript_edited INTEGER NOT NULL DEFAULT 0"
            )

    def _migration_v10_presentation(self, conn: ConnectionAdapter) -> None:
        """Migration 10: presentation consent records and per-recording summaries (WP9)."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS presentation_consents (
                consent_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                context TEXT NOT NULL,
                interview_id TEXT,
                policy_version TEXT NOT NULL,
                granted_at TEXT NOT NULL,
                withdrawn_at TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_presentation_consents_owner "
            "ON presentation_consents (owner_id, granted_at)"
        )
        if not self._has_column(conn, "sessions", "presentation_json"):
            conn.execute(
                "ALTER TABLE sessions ADD COLUMN presentation_json TEXT NOT NULL DEFAULT '{}'"
            )

    def get_schema_version(self) -> int:
        """Return latest applied schema migration version."""
        with self.connection() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
            return int(row["v"]) if row and row["v"] is not None else 0

    def check_health(self) -> tuple[bool, str]:
        """Verify database connectivity and required schema tables."""
        try:
            with self.connection() as conn:
                conn.execute("SELECT 1").fetchone()
                if self.is_postgres:
                    rows = conn.execute(
                        "SELECT tablename AS name FROM pg_tables WHERE schemaname = 'public'"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                tables = {row["name"] for row in rows}
                required = {
                    "sessions",
                    "audio_metrics",
                    "visual_metrics",
                    "session_feature_vectors",
                    "users",
                    "audit_log",
                    "llm_usage",
                    "interviews",
                    "interview_turns",
                    "answers",
                    "evaluations",
                    "jobs",
                    "job_contexts",
                    "resumes",
                    "resume_fields",
                    "candidate_profiles",
                    "questions",
                    "presentation_consents",
                }
                missing = sorted(required - tables)
                if missing:
                    return False, f"Missing database tables: {', '.join(missing)}"
            return True, "ok"
        except Exception as exc:
            return False, f"Database check failed: {type(exc).__name__}"

    @contextmanager
    def connection(self, ensure_schema: bool = True) -> Generator[ConnectionAdapter, None, None]:
        """Context manager providing an active database connection with commit/rollback."""
        if self.is_postgres:
            if self._pg_pool is None:
                raise DatabaseConnectionError("PostgreSQL connection pool is not initialized.")
            try:
                with self._pg_pool.connection() as raw_conn:
                    adapter = ConnectionAdapter(raw_conn, is_postgres=True)
                    if ensure_schema and not self._schema_initialized:
                        self._ensure_pg_schema(adapter)
                    try:
                        yield adapter
                        raw_conn.commit()
                    except Exception:
                        raw_conn.rollback()
                        raise
            except DatabaseConnectionError:
                raise
            except Exception as exc:
                # Re-raise sqlite/psycopg pool errors safely without leaking credentials
                import psycopg

                if isinstance(exc, (psycopg.OperationalError, psycopg.errors.Error)):
                    raise DatabaseConnectionError(
                        f"PostgreSQL operation failed ({type(exc).__name__})."
                    ) from exc
                raise
            return

        if self._is_memory and self._memory_conn is not None:
            with self._lock:
                adapter = ConnectionAdapter(self._memory_conn, is_postgres=False)
                try:
                    yield adapter
                    self._memory_conn.commit()
                except Exception:
                    self._memory_conn.rollback()
                    raise
            return

        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        adapter = ConnectionAdapter(conn, is_postgres=False)
        try:
            yield adapter
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def close(self) -> None:
        """Close persistent connections or PostgreSQL pool."""
        if self._pg_pool is not None:
            try:
                self._pg_pool.close()
            except Exception:
                pass
            self._pg_pool = None
        if self._memory_conn is not None:
            try:
                self._memory_conn.close()
            except sqlite3.Error:
                pass
            self._memory_conn = None


# Ordered migration registry. Append new (version, Database method) pairs here and bump
# CURRENT_SCHEMA_VERSION; never renumber or remove an applied migration.
MIGRATIONS: tuple[tuple[int, Callable[[Database, ConnectionAdapter], None]], ...] = (
    (1, Database._migration_v1_base),
    (2, Database._migration_v2_owner_isolation),
    (3, Database._migration_v3_auth_hardening),
    (4, Database._migration_v4_llm_usage),
    (5, Database._migration_v5_interview_core),
    (6, Database._migration_v6_job_context_resume),
    (7, Database._migration_v7_question_bank),
    (8, Database._migration_v8_orchestrator),
    (9, Database._migration_v9_voice_communication),
    (10, Database._migration_v10_presentation),
)

if MIGRATIONS[-1][0] != CURRENT_SCHEMA_VERSION:  # pragma: no cover - import-time guard
    raise RuntimeError("CURRENT_SCHEMA_VERSION must equal the last registered migration.")


_db_instance: Database | None = None
_db_lock = threading.Lock()


def get_database(db_path: str | None = None) -> Database:
    """Thread-safe accessor for the default Database instance."""
    global _db_instance
    with _db_lock:
        target = db_path or resolve_db_path()
        if _db_instance is None or _db_instance.db_path != target:
            if _db_instance is not None:
                _db_instance.close()
            _db_instance = Database(db_path=target)
        return _db_instance


def reset_database() -> None:
    """Reset the global database instance (useful between test suites)."""
    global _db_instance
    with _db_lock:
        if _db_instance is not None:
            _db_instance.close()
            _db_instance = None
