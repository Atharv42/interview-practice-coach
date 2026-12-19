"""Idempotent CLI migration utility copying local SQLite data to PostgreSQL (Neon).

Usage:
    python -m scripts.migrate_sqlite_to_postgres \
        --sqlite-path ./practice_coach.db \
        --postgres-url "postgresql://user:pass@ep-host.neon.tech/neondb?sslmode=require"
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

# Ensure backend root is importable when run directly
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.storage.database import Database, mask_dsn  # noqa: E402

# Interview domain (v5, decision log v8) and job context / resume / profile (v6) tables, copied
# verbatim in foreign-key order. Questions (v7): the shared bank is re-seeded by the target's own
# migration, so its rows conflict and are skipped; owner rows are copied. Presentation consent
# records (v10) are copied too.
INTERVIEW_TABLES: tuple[tuple[str, str], ...] = (
    ("questions", "question_id"),
    ("job_contexts", "job_context_id"),
    ("resumes", "resume_id"),
    ("resume_fields", "field_id"),
    ("candidate_profiles", "owner_id"),
    ("interviews", "interview_id"),
    ("interview_turns", "turn_id"),
    ("answers", "answer_id"),
    ("evaluations", "evaluation_id"),
    ("interview_decisions", "decision_id"),
    ("jobs", "job_id"),
    ("presentation_consents", "consent_id"),
)


def migrate_sqlite_to_target(
    sqlite_path: str,
    target_db: Database,
    dry_run: bool = False,
) -> dict[str, int]:
    """Copy users, sessions, metrics, and feature vectors from SQLite into target Database."""
    if not os.path.exists(sqlite_path):
        raise FileNotFoundError(f"Source SQLite database not found: {sqlite_path}")

    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    counts = {
        "users": 0,
        "sessions": 0,
        "audio_metrics": 0,
        "visual_metrics": 0,
        "session_feature_vectors": 0,
        "audit_log": 0,
        "llm_usage": 0,
        **{table: 0 for table, _ in INTERVIEW_TABLES},
    }

    try:
        src_tables = {
            r["name"]
            for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        users = (
            [dict(r) for r in src.execute("SELECT * FROM users").fetchall()]
            if "users" in src_tables
            else []
        )
        sessions = (
            [dict(r) for r in src.execute("SELECT * FROM sessions").fetchall()]
            if "sessions" in src_tables
            else []
        )
        audio_rows = (
            [dict(r) for r in src.execute("SELECT * FROM audio_metrics").fetchall()]
            if "audio_metrics" in src_tables
            else []
        )
        visual_rows = (
            [dict(r) for r in src.execute("SELECT * FROM visual_metrics").fetchall()]
            if "visual_metrics" in src_tables
            else []
        )
        fv_rows = (
            [dict(r) for r in src.execute("SELECT * FROM session_feature_vectors").fetchall()]
            if "session_feature_vectors" in src_tables
            else []
        )

        audit_rows = (
            [dict(r) for r in src.execute("SELECT * FROM audit_log").fetchall()]
            if "audit_log" in src_tables
            else []
        )

        counts["users"] = len(users)
        usage_rows = (
            [dict(r) for r in src.execute("SELECT * FROM llm_usage").fetchall()]
            if "llm_usage" in src_tables
            else []
        )

        counts["audit_log"] = len(audit_rows)
        counts["llm_usage"] = len(usage_rows)
        counts["sessions"] = len(sessions)
        counts["audio_metrics"] = len(audio_rows)
        counts["visual_metrics"] = len(visual_rows)
        counts["session_feature_vectors"] = len(fv_rows)

        interview_rows: dict[str, list[dict]] = {}
        for table, _pk in INTERVIEW_TABLES:
            interview_rows[table] = (
                [dict(r) for r in src.execute(f"SELECT * FROM {table}").fetchall()]
                if table in src_tables
                else []
            )
            counts[table] = len(interview_rows[table])

        if dry_run:
            return counts

        with target_db.connection() as conn:
            for u in users:
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, email, password_hash, created_at, role, status, token_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (user_id) DO NOTHING
                    """,
                    (
                        u["user_id"],
                        u["email"],
                        u["password_hash"],
                        u["created_at"],
                        u.get("role") or "candidate",
                        u.get("status") or "active",
                        int(u.get("token_version") or 0),
                    ),
                )

            for s in sessions:
                owner_id = s.get("owner_id") or "local"
                conn.execute(
                    """
                    INSERT INTO sessions (
                        session_id, owner_id, title, notes, created_at, duration_seconds,
                        language, presentation_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (session_id) DO NOTHING
                    """,
                    (
                        s["session_id"],
                        owner_id,
                        s.get("title"),
                        s.get("notes"),
                        s["created_at"],
                        s.get("duration_seconds", 0.0),
                        s.get("language", "en"),
                        s.get("presentation_json") or "{}",
                    ),
                )

            for a in audio_rows:
                conn.execute(
                    """
                    INSERT INTO audio_metrics (
                        session_id, has_metrics, transcript, language, language_probability,
                        total_duration_seconds, speaking_duration_seconds, total_words,
                        words_per_minute, articulation_rate_wpm, filler_words_count,
                        filler_words_ratio, filler_words_breakdown_json, pause_count,
                        total_pause_duration_seconds, average_pause_duration_seconds,
                        longest_pause_duration_seconds, pause_threshold_seconds,
                        pauses_json, segments_json, words_json, communication_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (session_id) DO NOTHING
                    """,
                    (
                        a["session_id"],
                        a.get("has_metrics", 1),
                        a.get("transcript", ""),
                        a.get("language", "en"),
                        a.get("language_probability", 1.0),
                        a.get("total_duration_seconds", 0.0),
                        a.get("speaking_duration_seconds", 0.0),
                        a.get("total_words", 0),
                        a.get("words_per_minute", 0.0),
                        a.get("articulation_rate_wpm", 0.0),
                        a.get("filler_words_count", 0),
                        a.get("filler_words_ratio", 0.0),
                        a.get("filler_words_breakdown_json", "{}"),
                        a.get("pause_count", 0),
                        a.get("total_pause_duration_seconds", 0.0),
                        a.get("average_pause_duration_seconds", 0.0),
                        a.get("longest_pause_duration_seconds", 0.0),
                        a.get("pause_threshold_seconds", 0.5),
                        a.get("pauses_json", "[]"),
                        a.get("segments_json", "[]"),
                        a.get("words_json", "[]"),
                        a.get("communication_json") or "{}",
                    ),
                )

            for v in visual_rows:
                conn.execute(
                    """
                    INSERT INTO visual_metrics (
                        session_id, total_duration_seconds, frames_analyzed,
                        face_detected_ratio, centered_gaze_ratio, gaze_distribution_json,
                        head_stability_score, head_movement_variance, hands_visible_ratio,
                        hand_gestures_per_minute, tracking_notes_json, ethical_disclaimer
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (session_id) DO NOTHING
                    """,
                    (
                        v["session_id"],
                        v.get("total_duration_seconds", 0.0),
                        v.get("frames_analyzed", 0),
                        v.get("face_detected_ratio", 0.0),
                        v.get("centered_gaze_ratio", 0.0),
                        v.get("gaze_distribution_json", "{}"),
                        v.get("head_stability_score", 0.0),
                        v.get("head_movement_variance", 0.0),
                        v.get("hands_visible_ratio", 0.0),
                        v.get("hand_gestures_per_minute", 0.0),
                        v.get("tracking_notes_json", "[]"),
                        v.get("ethical_disclaimer", ""),
                    ),
                )

            for fv in fv_rows:
                conn.execute(
                    """
                    INSERT INTO session_feature_vectors (
                        session_id, session_index, timestamp_iso, has_audio, has_visual,
                        words_per_minute, articulation_rate_wpm, filler_words_ratio,
                        average_pause_duration_seconds, pause_frequency_per_minute,
                        centered_gaze_ratio, head_stability_score, hand_gestures_per_minute
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (session_id) DO NOTHING
                    """,
                    (
                        fv["session_id"],
                        fv.get("session_index", 0),
                        fv.get("timestamp_iso"),
                        fv.get("has_audio", 0),
                        fv.get("has_visual", 0),
                        fv.get("words_per_minute", 0.0),
                        fv.get("articulation_rate_wpm", 0.0),
                        fv.get("filler_words_ratio", 0.0),
                        fv.get("average_pause_duration_seconds", 0.0),
                        fv.get("pause_frequency_per_minute", 0.0),
                        fv.get("centered_gaze_ratio", 0.0),
                        fv.get("head_stability_score", 0.0),
                        fv.get("hand_gestures_per_minute", 0.0),
                    ),
                )

            for row in audit_rows:
                conn.execute(
                    """
                    INSERT INTO audit_log (
                        audit_id, actor_id, action, target_type, target_id, detail_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (audit_id) DO NOTHING
                    """,
                    (
                        row["audit_id"],
                        row["actor_id"],
                        row["action"],
                        row.get("target_type"),
                        row.get("target_id"),
                        row.get("detail_json") or "{}",
                        row["created_at"],
                    ),
                )

            for row in usage_rows:
                conn.execute(
                    """
                    INSERT INTO llm_usage (
                        usage_id, created_at, provider, model, purpose, outcome, error_type,
                        status_code, input_tokens, output_tokens, latency_ms, owner_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (usage_id) DO NOTHING
                    """,
                    (
                        row["usage_id"],
                        row["created_at"],
                        row["provider"],
                        row["model"],
                        row["purpose"],
                        row["outcome"],
                        row.get("error_type"),
                        row.get("status_code"),
                        row.get("input_tokens"),
                        row.get("output_tokens"),
                        int(row.get("latency_ms") or 0),
                        row.get("owner_id"),
                    ),
                )

            for table, pk in INTERVIEW_TABLES:
                for row in interview_rows[table]:
                    columns = list(row.keys())
                    placeholders = ", ".join("?" for _ in columns)
                    conn.execute(
                        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) "
                        f"ON CONFLICT ({pk}) DO NOTHING",
                        tuple(row[c] for c in columns),
                    )

        return counts
    finally:
        src.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Migrate Interview Practice Coach SQLite sessions to Neon PostgreSQL."
    )
    parser.add_argument(
        "--sqlite-path",
        default=str(BACKEND_DIR / "practice_coach.db"),
        help="Path to source SQLite database file",
    )
    parser.add_argument(
        "--postgres-url",
        default=os.getenv("DATABASE_URL", ""),
        help="Target PostgreSQL / Neon connection URL (defaults to DATABASE_URL env var)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count rows without writing to target database",
    )
    args = parser.parse_args()

    if not args.postgres_url:
        raise SystemExit("Error: provide --postgres-url or set DATABASE_URL.")

    target = Database(db_path=args.postgres_url)
    try:
        migrated = migrate_sqlite_to_target(
            sqlite_path=args.sqlite_path,
            target_db=target,
            dry_run=args.dry_run,
        )
        action = "Dry-run inspected" if args.dry_run else "Migrated"
        print(f"{action} into {mask_dsn(target.db_path)}: {migrated}")
    finally:
        target.close()


if __name__ == "__main__":
    main()
