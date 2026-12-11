"""Deployment readiness, security, persistence, and end-to-end verification tests."""

import io
import math
import os
import struct
import wave

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.sessions import get_session_repo
from app.main import app
from app.models.session import SessionCreateRequest
from app.pipeline.audio_transcriber import AudioTranscriber
from app.pipeline.coaching_engine import evaluate_coaching
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.session_repository import SessionRepository


def _build_pcm_wav(duration_seconds: float = 1.2, sample_rate: int = 16000) -> bytes:
    """Create a valid mono 16-bit PCM WAV byte buffer for real PyAV/Whisper decoding tests."""
    buf = io.BytesIO()
    n_frames = int(duration_seconds * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            sample = int(2000 * math.sin(2 * math.pi * 440.0 * (i / sample_rate)))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Isolate database, upload temp directory, and environment variables per test."""
    db_path = tmp_path / "staging_test.db"
    upload_dir = tmp_path / "uploads"
    cache_dir = tmp_path / "models_cache"
    upload_dir.mkdir()
    cache_dir.mkdir()

    monkeypatch.setenv("PRACTICE_COACH_DB_PATH", str(db_path))
    monkeypatch.setenv("UPLOAD_TEMP_DIR", str(upload_dir))
    monkeypatch.setenv("HF_HOME", str(cache_dir))
    monkeypatch.setenv("WHISPER_DOWNLOAD_ROOT", str(cache_dir))
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("BETA_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("ALLOW_UNAUTHENTICATED_ACCESS", raising=False)
    monkeypatch.delenv("AI_COACHING_API_KEY", raising=False)

    reset_database()
    db = Database(db_path=str(db_path))
    repo = SessionRepository(db=db)
    app.dependency_overrides[get_session_repo] = lambda: repo

    yield {
        "db_path": db_path,
        "upload_dir": upload_dir,
        "cache_dir": cache_dir,
        "db": db,
        "repo": repo,
    }

    app.dependency_overrides.clear()
    db.close()
    reset_database()


def test_health_and_readiness_endpoints(isolated_env):
    """Verify /health and /health/ready expose deployment status without secrets."""
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        h_data = health.json()
        assert h_data["status"] == "healthy"
        assert h_data["database_status"] == "ok"
        assert h_data["ai_credentials_configured"] is False

        ready = client.get("/health/ready")
        assert ready.status_code == 200
        r_data = ready.json()
        assert r_data["status"] == "ready"
        assert r_data["database"] == "ok"
        assert r_data["upload_temp_dir"] == "ok"
        assert r_data["model_cache_dir"] == "ok"


def test_staging_fail_closed_without_beta_token(isolated_env, monkeypatch):
    """Verify staging mode locks /api/v1/* and marks readiness degraded when token is unset."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_ACCESS", "false")
    monkeypatch.delenv("BETA_ACCESS_TOKEN", raising=False)

    with TestClient(app) as client:
        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["auth_config"] == "missing_auth_secret_or_beta_token"

        sessions_res = client.get("/api/v1/sessions")
        assert sessions_res.status_code == 503

        auth_status = client.get("/api/v1/auth/status")
        assert auth_status.status_code == 200
        assert auth_status.json()["auth_required"] is True
        assert auth_status.json()["access_configured"] is False


def test_beta_access_token_protects_rest_and_websocket(isolated_env, monkeypatch):
    """Verify valid beta token is enforced across REST endpoints and WebSocket upgrades."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("BETA_ACCESS_TOKEN", "stage-secret-123")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://staging.example.com")

    with TestClient(app) as client:
        # Unauthenticated REST rejected
        assert client.get("/api/v1/sessions").status_code == 401
        coach_res = client.post("/api/v1/coaching/evaluate", json={"transcript": "hi"})
        assert coach_res.status_code == 401

        # Wrong token rejected
        assert (
            client.get(
                "/api/v1/sessions",
                headers={"X-Beta-Access-Key": "wrong-token"},
            ).status_code
            == 401
        )

        # Verify endpoint checks token cleanly
        assert (
            client.post(
                "/api/v1/auth/verify",
                headers={"X-Beta-Access-Key": "stage-secret-123"},
            ).status_code
            == 200
        )

        # Valid X-Beta-Access-Key and Bearer headers succeed
        assert (
            client.get(
                "/api/v1/sessions",
                headers={"X-Beta-Access-Key": "stage-secret-123"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/sessions",
                headers={"Authorization": "Bearer stage-secret-123"},
            ).status_code
            == 200
        )

        # WebSocket rejects missing token
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/api/v1/ws/practice") as ws:
                ws.receive_json()

        # WebSocket rejects disallowed origin
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/api/v1/ws/practice?token=stage-secret-123",
                headers={"Origin": "https://evil.example.com"},
            ) as ws:
                ws.receive_json()

        # WebSocket succeeds with matching origin and valid token
        with client.websocket_connect(
            "/api/v1/ws/practice?token=stage-secret-123",
            headers={"Origin": "https://staging.example.com"},
        ) as ws:
            ready_msg = ws.receive_json()
            assert ready_msg["type"] == "stream_ready"


def test_sqlite_persistence_across_restarts_and_migrations(isolated_env):
    """Verify sessions and schema_migrations survive Database close and reopen."""
    db_path = str(isolated_env["db_path"])
    repo1 = isolated_env["repo"]
    assert isolated_env["db"].get_schema_version() == CURRENT_SCHEMA_VERSION

    repo1.create_session(
        SessionCreateRequest(
            session_id="persist_restart_01",
            title="Restart Durability Test",
            transcript="At my previous role, I implemented caching and reduced latency by 30%.",
            duration_seconds=42.0,
        )
    )
    isolated_env["db"].close()

    # Reopen from disk simulating container/process restart
    restarted_db = Database(db_path=db_path)
    try:
        assert restarted_db.get_schema_version() == CURRENT_SCHEMA_VERSION
        repo2 = SessionRepository(db=restarted_db)
        loaded = repo2.get_session("persist_restart_01")
        assert loaded is not None
        assert loaded.title == "Restart Durability Test"
        assert loaded.duration_seconds == 42.0
    finally:
        restarted_db.close()


def test_audio_validator_blocks_spoofed_wav_and_cleans_temp_files(isolated_env, monkeypatch):
    """Verify magic-byte spoofing is blocked and temp uploads directory remains clean."""
    upload_dir = isolated_env["upload_dir"]
    with TestClient(app) as client:
        # Text payload disguised with .wav extension must be rejected
        spoofed = io.BytesIO(b"This is plain text pretending to be a WAV audio container." * 5)
        res = client.post(
            "/api/v1/audio/analyze",
            files={"file": ("spoof.wav", spoofed, "audio/wav")},
        )
        assert res.status_code == 400
        assert "does not match expected audio format" in res.json()["detail"]
        assert list(upload_dir.iterdir()) == []

        # Size limit enforcement
        monkeypatch.setenv("MAX_UPLOAD_SIZE_MB", "1")
        oversized = b"RIFF" + (2_000_000).to_bytes(4, "little") + b"WAVE" + (b"\x00" * 1_200_000)
        res_big = client.post(
            "/api/v1/audio/analyze",
            files={"file": ("huge.wav", io.BytesIO(oversized), "audio/wav")},
        )
        assert res_big.status_code == 413
        assert list(upload_dir.iterdir()) == []


def test_real_audio_pipeline_with_wav_and_temp_cleanup(isolated_env, monkeypatch):
    """Execute real PyAV/faster-whisper audio pipeline on generated WAV and verify cleanup."""
    # Point cache to user HF cache if available to avoid offline network downloads
    user_hf = os.path.join(os.path.expanduser("~"), ".cache", "huggingface")
    if os.path.isdir(user_hf):
        monkeypatch.setenv("HF_HOME", user_hf)
        monkeypatch.delenv("WHISPER_DOWNLOAD_ROOT", raising=False)

    wav_bytes = _build_pcm_wav(duration_seconds=1.2)
    upload_dir = isolated_env["upload_dir"]

    # Skip gracefully only if running completely offline with no cached model weights
    try:
        AudioTranscriber.get_instance().ensure_loaded()
    except Exception as exc:
        pytest.skip(f"Whisper model weights unavailable in offline environment: {exc}")

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/audio/analyze",
            files={"file": ("sample_tone.wav", io.BytesIO(wav_bytes), "audio/wav")},
            data={"pause_threshold": "0.5", "language": "en"},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["filename"] == "sample_tone.wav"
        assert data["metrics"]["total_duration_seconds"] >= 1.0
        assert list(upload_dir.iterdir()) == []


def test_analytics_zero_variance_no_nan_and_empty_sessions_excluded(isolated_env):
    """Verify identical/zero-variance sessions never emit NaN or 500 errors."""
    repo = isolated_env["repo"]
    # Empty session without audio/visual metrics should be excluded from analytics
    repo.create_session(SessionCreateRequest(session_id="empty_zombie", title="Empty"))
    assert repo.get_all_feature_vectors() == []

    # 3 identical sessions via aggregate endpoint must return finite JSON (no NaN)
    with TestClient(app) as client:
        payload = {
            "sessions": [{"session_id": f"identical_{i}", "session_index": i} for i in range(3)]
        }
        res = client.post("/api/v1/analytics/aggregate", json=payload)
        assert res.status_code == 200
        data = res.json()
        assert data["pca"]["is_fallback"] is True
        assert data["pca"]["explained_variance_ratio"] == []


def test_websocket_disconnect_empty_does_not_persist_zombie_session(isolated_env):
    """Verify disconnecting before sending media does not create empty DB rows."""
    repo = isolated_env["repo"]
    with TestClient(app) as client:
        with client.websocket_connect("/api/v1/ws/practice") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "stream_ready"

    summaries, total = repo.list_sessions()
    assert total == 0
    assert summaries == []


def test_uvicorn_websocket_protocol_available():
    """Verify Uvicorn resolves an active WebSocket server protocol for real deployments."""
    import uvicorn

    cfg = uvicorn.Config("app.main:app", ws="auto")
    cfg.load()
    assert cfg.ws_protocol_class is not None


def test_coaching_graceful_fallback_without_ai_credentials(isolated_env):
    """Verify coaching works cleanly without AI API keys and exposes beta metadata."""
    res = evaluate_coaching(
        transcript="At my previous role we migrated a service and reduced latency by 30%.",
        question_prompt="Tell me about a project.",
    )
    assert res.evaluation_mode == "rule_based_beta"
    assert res.ai_credentials_configured is False
    assert res.is_verified_scoring is False
    assert all("enthusiasm" not in s.lower() for s in res.top_strengths)
