"""Tests for Neon PostgreSQL migration, user isolation, free-tier providers, and demo mode."""

from __future__ import annotations

import io
import sqlite3
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_user_repo
from app.api.sessions import get_session_repo
from app.main import app
from app.pipeline.audio_transcriber import AudioTranscriber
from app.pipeline.transcription_provider import (
    ExternalTranscriptionProvider,
    TranscriptionUnavailableError,
    resolve_transcription_service,
)
from app.storage.database import (
    CURRENT_SCHEMA_VERSION,
    Database,
    DatabaseConnectionError,
    adapt_sql_placeholders,
    mask_dsn,
    normalize_postgres_dsn,
    reset_database,
)
from app.storage.session_repository import SessionRepository
from app.storage.user_repository import UserRepository
from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_target


@pytest.fixture
def free_tier_env(tmp_path, monkeypatch):
    """Provide isolated SQLite DB and staging env settings per test."""
    db_path = tmp_path / "free_tier_test.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    monkeypatch.setenv("PRACTICE_COACH_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPLOAD_TEMP_DIR", str(upload_dir))
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("AUTH_SECRET", "test-signing-secret-xyz")
    monkeypatch.setenv("BETA_ACCESS_TOKEN", "invite-pass-2026")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_ACCESS", "false")
    monkeypatch.setenv("ALLOW_OPEN_REGISTRATION", "false")
    monkeypatch.delenv("TRANSCRIPTION_API_KEY", raising=False)
    monkeypatch.delenv("AI_COACHING_API_KEY", raising=False)

    reset_database()
    db = Database(db_path=str(db_path))
    s_repo = SessionRepository(db=db)
    u_repo = UserRepository(db=db)
    app.dependency_overrides[get_session_repo] = lambda: s_repo
    app.dependency_overrides[get_user_repo] = lambda: u_repo

    yield {"db": db, "s_repo": s_repo, "u_repo": u_repo, "db_path": db_path, "tmp_path": tmp_path}

    app.dependency_overrides.clear()
    db.close()
    reset_database()


def test_multi_user_registration_login_and_strict_data_isolation(free_tier_env):
    """Verify User A and User B are strictly isolated across sessions, analytics, and WS."""
    with TestClient(app) as client:
        # Wrong invite code blocked
        bad_reg = client.post(
            "/api/v1/auth/register",
            json={"email": "alice@example.com", "password": "Password123!", "invite_code": "wrong"},
        )
        assert bad_reg.status_code == 403

        # Register Alice and Bob
        alice_reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "alice@example.com",
                "password": "Password123!",
                "invite_code": "invite-pass-2026",
            },
        )
        assert alice_reg.status_code == 201
        alice_token = alice_reg.json()["access_token"]
        alice_headers = {"Authorization": f"Bearer {alice_token}"}

        bob_reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "bob@example.com",
                "password": "Password456!",
                "invite_code": "invite-pass-2026",
            },
        )
        assert bob_reg.status_code == 201
        bob_token = bob_reg.json()["access_token"]
        bob_headers = {"Authorization": f"Bearer {bob_token}"}

        # Duplicate email blocked
        dup = client.post(
            "/api/v1/auth/register",
            json={
                "email": "alice@example.com",
                "password": "Password123!",
                "invite_code": "invite-pass-2026",
            },
        )
        assert dup.status_code == 409

        # Wrong password rejected, valid login works
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": "alice@example.com", "password": "wrong"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": "alice@example.com", "password": "Password123!"},
            ).status_code
            == 200
        )

        # Alice creates a private session
        create_res = client.post(
            "/api/v1/sessions",
            headers=alice_headers,
            json={
                "session_id": "alice_secret_sess",
                "title": "Alice Confidential Practice",
                "transcript": "At my previous company I implemented Redis caching and saved 40%.",
                "duration_seconds": 45.0,
            },
        )
        assert create_res.status_code == 201

        # Alice sees her own session
        assert client.get("/api/v1/sessions", headers=alice_headers).json()["total"] == 1
        assert (
            client.get("/api/v1/sessions/alice_secret_sess", headers=alice_headers).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/coaching/sessions/alice_secret_sess", headers=alice_headers
            ).status_code
            == 200
        )

        # Bob MUST NOT view, list, coach, or delete Alice's session
        assert client.get("/api/v1/sessions", headers=bob_headers).json()["total"] == 0
        assert (
            client.get("/api/v1/sessions/alice_secret_sess", headers=bob_headers).status_code == 404
        )
        assert (
            client.get(
                "/api/v1/coaching/sessions/alice_secret_sess", headers=bob_headers
            ).status_code
            == 404
        )
        assert (
            client.delete("/api/v1/sessions/alice_secret_sess", headers=bob_headers).status_code
            == 404
        )
        assert (
            client.get("/api/v1/sessions/analytics/summary", headers=bob_headers).json()[
                "total_sessions_analyzed"
            ]
            == 0
        )

        # WebSocket session created by Alice belongs only to Alice
        with client.websocket_connect(f"/api/v1/ws/practice/alice_ws_01?token={alice_token}") as ws:
            assert ws.receive_json()["type"] == "stream_ready"
            ws.send_json(
                {
                    "type": "visual_frame",
                    "frame": {"timestamp": 1.0, "nose_tip": {"x": 0.5, "y": 0.5}},
                }
            )
            ws.receive_json()
            ws.send_json({"type": "stream_stop"})
            report = ws.receive_json()["report"]
            assert report["saved_to_db"] is True

        assert client.get("/api/v1/sessions/alice_ws_01", headers=alice_headers).status_code == 200
        assert client.get("/api/v1/sessions/alice_ws_01", headers=bob_headers).status_code == 404


def test_v1_sqlite_upgrade_migration_preserves_existing_data(tmp_path):
    """Verify upgrading an existing v1 SQLite file (without owner_id) preserves all rows."""
    legacy_db_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(str(legacy_db_path))
    conn.executescript(
        """
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            title TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            duration_seconds REAL NOT NULL DEFAULT 0.0,
            language TEXT NOT NULL DEFAULT 'en'
        );
        CREATE TABLE audio_metrics (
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
            words_json TEXT NOT NULL DEFAULT '[]'
        );
        CREATE TABLE visual_metrics (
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
            ethical_disclaimer TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE session_feature_vectors (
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
            hand_gestures_per_minute REAL NOT NULL DEFAULT 0.0
        );
        INSERT INTO sessions (session_id, title, created_at, duration_seconds)
        VALUES ('legacy_01', 'Pre-Migration Session', '2026-10-01T10:00:00Z', 30.0);
        INSERT INTO audio_metrics (session_id, transcript, total_words, words_per_minute)
        VALUES ('legacy_01', 'Legacy transcript preserved.', 3, 120.0);
        """
    )
    conn.commit()
    conn.close()

    upgraded = Database(db_path=str(legacy_db_path))
    try:
        assert upgraded.get_schema_version() == CURRENT_SCHEMA_VERSION
        ok, msg = upgraded.check_health()
        assert ok is True
        assert msg == "ok"

        repo = SessionRepository(db=upgraded)
        loaded = repo.get_session("legacy_01", owner_id="local")
        assert loaded is not None
        assert loaded.title == "Pre-Migration Session"
        assert loaded.transcript == "Legacy transcript preserved."
    finally:
        upgraded.close()


def test_sqlite_to_target_data_migration_script_idempotent(tmp_path):
    """Verify migrate_sqlite_to_target copies all records idempotently without loss."""
    src_path = tmp_path / "source.db"
    dst_path = tmp_path / "target.db"

    src_db = Database(db_path=str(src_path))
    u_repo = UserRepository(db=src_db)
    s_repo = SessionRepository(db=src_db)

    usr = u_repo.create_user("migrate@example.com", "hashedpw")
    from app.models.session import SessionCreateRequest

    s_repo.create_session(
        SessionCreateRequest(
            session_id="mig_sess_01",
            title="Migrated Practice",
            transcript="This session survived migration.",
            duration_seconds=25.0,
        ),
        owner_id=usr.user_id,
    )
    src_db.close()

    target_db = Database(db_path=str(dst_path))
    try:
        dry_counts = migrate_sqlite_to_target(str(src_path), target_db, dry_run=True)
        assert dry_counts["users"] == 1
        assert dry_counts["sessions"] == 1

        # Migrate twice to confirm ON CONFLICT idempotency
        migrate_sqlite_to_target(str(src_path), target_db, dry_run=False)
        migrate_sqlite_to_target(str(src_path), target_db, dry_run=False)

        migrated_user = UserRepository(db=target_db).get_user_by_email("migrate@example.com")
        assert migrated_user is not None
        loaded = SessionRepository(db=target_db).get_session("mig_sess_01", owner_id=usr.user_id)
        assert loaded is not None
        assert loaded.transcript == "This session survived migration."
    finally:
        target_db.close()


def test_postgres_dsn_helpers_and_db_connection_error_handling(free_tier_env):
    """Verify Neon DSN normalization, secret masking, SQL placeholders, and 503 DB error handler."""
    raw_neon = "postgres://alice:supersecret@ep-cool.us-east-2.aws.neon.tech/neondb"
    normalized = normalize_postgres_dsn(raw_neon)
    assert normalized.startswith("postgresql://")
    assert "sslmode=require" in normalized
    assert "supersecret" not in mask_dsn(normalized)
    assert "***" in mask_dsn(normalized)
    assert adapt_sql_placeholders("SELECT * FROM sessions WHERE id = ?", True) == (
        "SELECT * FROM sessions WHERE id = %s"
    )

    class BrokenRepo:
        def list_sessions(self, **kwargs):
            raise DatabaseConnectionError("Neon unreachable")

    app.dependency_overrides[get_session_repo] = lambda: BrokenRepo()
    with TestClient(app) as client:
        res = client.get("/api/v1/sessions", headers={"X-Beta-Access-Key": "invite-pass-2026"})
        assert res.status_code == 503
        assert res.json()["error"] == "Database Unavailable"


def test_low_memory_guard_and_external_transcription_provider(tmp_path, monkeypatch):
    """Verify Render 512MB low-memory model block and external Whisper API integration/fallback."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("LOW_MEMORY_MODE", "true")
    monkeypatch.setenv("ENABLE_LOCAL_WHISPER", "false")
    monkeypatch.delenv("TRANSCRIPTION_API_KEY", raising=False)

    # Disabled local Whisper without external key raises explicit unavailable error
    with pytest.raises(TranscriptionUnavailableError):
        resolve_transcription_service()

    # Large local model blocked in LOW_MEMORY_MODE
    big_transcriber = AudioTranscriber(model_size="medium")
    with pytest.raises(RuntimeError, match="LOW_MEMORY_MODE"):
        big_transcriber._get_model()

    # External provider parses verbose_json cleanly
    dummy_wav = tmp_path / "sample.wav"
    dummy_wav.write_bytes(b"RIFF" + (36).to_bytes(4, "little") + b"WAVE" + b"\x00" * 32)

    mock_json = {
        "text": "I built a rate limiter.",
        "language": "en",
        "segments": [{"id": 0, "start": 0.0, "end": 2.0, "text": "I built a rate limiter."}],
        "words": [
            {"word": "I", "start": 0.0, "end": 0.2},
            {"word": "built", "start": 0.3, "end": 0.7},
            {"word": "a", "start": 0.8, "end": 0.9},
            {"word": "rate", "start": 1.0, "end": 1.4},
            {"word": "limiter.", "start": 1.5, "end": 2.0},
        ],
    }

    class FakeResp:
        status_code = 200

        def json(self):
            return mock_json

    provider = ExternalTranscriptionProvider(
        api_url="https://api.example.com/audio/transcriptions",
        api_key="test-key",
        model="whisper-large-v3-turbo",
    )
    with patch("httpx.Client.post", return_value=FakeResp()):
        text, lang, prob, segments, words = provider.transcribe(str(dummy_wav), language="en")
    assert text == "I built a rate limiter."
    assert lang == "en"
    assert len(segments) == 1
    assert len(words) == 5

    # External failure raises TranscriptionUnavailableError instead of fabricating transcript
    with patch("httpx.Client.post", side_effect=httpx.ConnectError("offline")):
        with pytest.raises(TranscriptionUnavailableError):
            provider.transcribe(str(dummy_wav), language="en")

    # Audio API returns 503 when no provider is configured
    with TestClient(app) as client:
        monkeypatch.setenv("BETA_ACCESS_TOKEN", "invite-pass-2026")
        res = client.post(
            "/api/v1/audio/analyze",
            headers={"X-Beta-Access-Key": "invite-pass-2026"},
            files={"file": ("test.wav", io.BytesIO(dummy_wav.read_bytes()), "audio/wav")},
        )
        assert res.status_code == 503


def test_safe_demo_mode_public_and_isolated_from_real_data(free_tier_env):
    """Verify Safe Demo Mode returns synthetic data without requiring auth or exposing DB rows."""
    s_repo = free_tier_env["s_repo"]
    from app.models.session import SessionCreateRequest

    s_repo.create_session(
        SessionCreateRequest(
            session_id="private_real_sess",
            title="Real Secret Recording",
            transcript="Confidential company details.",
        ),
        owner_id="usr_private",
    )

    with TestClient(app) as client:
        demo_res = client.get("/api/v1/demo/overview")
        assert demo_res.status_code == 200
        data = demo_res.json()
        assert data["is_demo"] is True
        assert data["sample_session"]["session_id"] == "demo_sample_01"
        assert "Confidential company details" not in str(data)
        assert data["sample_analytics"]["total_sessions_analyzed"] == 4
