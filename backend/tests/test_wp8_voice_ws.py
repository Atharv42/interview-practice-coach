"""WP8: contextual filler rules, NOT_ASSESSED metric states, recording quality, turn-based voice
answers (no_speech, transcript correction, takes), and WebSocket protocol v2."""

from __future__ import annotations

import asyncio
import math
import struct
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api import ws_v2
from app.api.auth import get_user_repo
from app.api.interviews import get_interview_repo, get_voice_transcriber
from app.api.sessions import get_session_repo
from app.interview.repository import InterviewRepository
from app.main import app
from app.models.audio import AudioSegment, WordTimestamp
from app.pipeline.audio_features import compute_audio_metrics, detect_filler_words
from app.pipeline.audio_quality import analyze_audio_quality, analyze_samples
from app.pipeline.coaching_engine import generate_delivery_advice
from app.pipeline.transcription_provider import TranscriptionUnavailableError
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.session_repository import SessionRepository
from app.storage.user_repository import UserRepository


def _words(text: str, gap: float = 0.1, word_len: float = 0.3, prob: float = 1.0):
    out, t = [], 0.0
    for token in text.split():
        out.append(WordTimestamp(word=token, start=t, end=t + word_len, probability=prob))
        t += word_len + gap
    return out


def _fillers(text: str) -> dict[str, int]:
    return detect_filler_words(_words(text))[1]


# ---------------------------------------------------------------- contextual filler rules


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We used a tool like Kafka for the queue.", {}),
        ("I like Python because it is readable.", {}),
        ("It looks like the cache was cold.", {}),
        ("It was, like, really slow under load.", {"like": 1}),
        ("So, um, I started with the logs.", {"so": 1, "um": 1}),
        ("So I started by reading the logs.", {"so": 1}),
        ("We added an index so that reads were faster.", {}),
        ("Latency was bad. So far we had no alerts.", {}),
        ("We sharded by tenant, right? That kept hot spots apart.", {"right": 1}),
        ("Yes, that's right. The index helped.", {}),
        ("We picked the right index for the query.", {}),
        ("Um, you know, it basically worked.", {"um": 1, "you know": 1, "basically": 1}),
    ],
)
def test_contextual_filler_rules(text, expected):
    assert _fillers(text) == expected


def test_pause_counts_as_filler_boundary():
    words = [
        WordTimestamp(word="It", start=0.0, end=0.2),
        WordTimestamp(word="was", start=0.3, end=0.5),
        WordTimestamp(word="like", start=1.5, end=1.7),  # 1 s pause before "like"
        WordTimestamp(word="slow", start=2.6, end=2.9),  # and after it
    ]
    assert detect_filler_words(words)[1] == {"like": 1}


# ---------------------------------------------------------------- metric states


def test_no_speech_marks_every_speech_metric_not_assessed():
    metrics = compute_audio_metrics(words=[], total_audio_duration=8.0)
    for name in ("pace", "fillers", "pauses", "transcript_confidence"):
        assert metrics.metric_states[name].state == "not_assessed"
        assert metrics.metric_states[name].reason == "no_speech"
    assert metrics.metric_states["audio_quality"].reason == "audio_not_decodable"


def test_short_answer_leaves_rates_not_assessed_but_pauses_measured():
    metrics = compute_audio_metrics(
        words=_words("Yes I would add an index"), total_audio_duration=3
    )
    assert metrics.metric_states["pace"].reason == "insufficient_sample"
    assert metrics.metric_states["fillers"].reason == "insufficient_sample"
    assert metrics.metric_states["pauses"].state == "assessed"
    advice = generate_delivery_advice(metrics, None)
    assert advice.pacing_feedback.startswith("Pace was not assessed")
    assert "WPM" not in advice.overall_delivery_summary


def test_long_answer_is_assessed_with_confidence_when_reported():
    text = " ".join(["word"] * 40)
    metrics = compute_audio_metrics(words=_words(text, prob=0.4), total_audio_duration=16.0)
    assert metrics.metric_states["pace"].state == "assessed"
    assert metrics.transcript_confidence is not None
    assert metrics.transcript_confidence.low_confidence_word_ratio == 1.0
    assert 0.0 <= metrics.silence_ratio <= 1.0
    no_probs = compute_audio_metrics(words=_words(text), total_audio_duration=16.0)
    assert no_probs.transcript_confidence is None
    assert (
        no_probs.metric_states["transcript_confidence"].reason
        == "provider_did_not_report_confidence"
    )


# ---------------------------------------------------------------- recording quality

SR = 16000


def _tone(seconds=2.0, amp=0.3, noise=0.0, seed=1):
    t = np.arange(int(SR * seconds)) / SR
    speech = amp * np.sin(2 * math.pi * 220 * t) * (np.sin(2 * math.pi * 1.5 * t) > 0)
    rng = np.random.default_rng(seed)
    return (speech + noise * rng.standard_normal(t.size)).astype(np.float32)


def test_quality_clean_clipped_quiet_and_noisy():
    assert analyze_samples(_tone()).warnings == []
    assert "clipping" in analyze_samples(np.clip(_tone(amp=3.0), -1, 1)).warnings
    assert "too_quiet" in analyze_samples(_tone(amp=0.002)).warnings
    assert "background_noise" in analyze_samples(_tone(amp=0.05, noise=0.05)).warnings
    assert analyze_samples(np.zeros(10, dtype=np.float32)) is None


def _write_wav(path, samples: np.ndarray) -> str:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return str(path)


def test_quality_decodes_wav_and_rejects_garbage(tmp_path):
    q = analyze_audio_quality(_write_wav(tmp_path / "a.wav", _tone(seconds=1.5)))
    assert q is not None and q.peak_dbfs < 0
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"RIFF" + struct.pack("<I", 4) + b"junk" * 10)
    assert analyze_audio_quality(str(bad)) is None


# ---------------------------------------------------------------- voice answers (API)

ANSWER = (
    "So, um, I would add a B-tree index on the email column, like, so lookups stop scanning "
    "the whole table, and then confirm with the query plan that latency drops, right?"
)


class FakeTranscriber:
    def __init__(self, text=ANSWER, fail=False):
        self.text = text
        self.fail = fail
        self.calls = 0

    def transcribe(self, audio_path, language="en"):
        self.calls += 1
        if self.fail:
            raise TranscriptionUnavailableError("no provider")
        words = _words(self.text, prob=0.9) if self.text else []
        segments = (
            [AudioSegment(id=0, start=0.0, end=words[-1].end, text=self.text, words=words)]
            if words
            else []
        )
        return self.text, "en", 0.99, segments, words


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "wp8.db"
    monkeypatch.setenv("PRACTICE_COACH_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPLOAD_TEMP_DIR", str(tmp_path / "up"))
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("AUTH_SECRET", "unit-test-signing-secret")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_ACCESS", "false")
    monkeypatch.setenv("ALLOW_OPEN_REGISTRATION", "true")
    monkeypatch.setenv("EVALUATION_KICK_INLINE", "false")
    monkeypatch.delenv("BETA_ACCESS_TOKEN", raising=False)
    reset_database()
    db = Database(db_path=str(db_path))
    repo = InterviewRepository(db=db)
    fake = FakeTranscriber()
    app.dependency_overrides[get_user_repo] = lambda: UserRepository(db=db)
    app.dependency_overrides[get_interview_repo] = lambda: repo
    app.dependency_overrides[get_session_repo] = lambda: SessionRepository(db=db)
    app.dependency_overrides[get_voice_transcriber] = lambda: fake
    wav = _write_wav(tmp_path / "answer.wav", _tone(seconds=12.0))
    with TestClient(app) as client:
        yield {"client": client, "db": db, "repo": repo, "fake": fake, "wav": wav, "tmp": tmp_path}
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def _user(client, email):
    res = client.post("/api/v1/auth/register", json={"email": email, "password": "Password123!"})
    assert res.status_code == 201, res.text
    return res.json()["access_token"], {"Authorization": f"Bearer {res.json()['access_token']}"}


def _started(client, h):
    created = client.post(
        "/api/v2/interviews", json={"role_title": "Backend Engineer", "adaptive": False}, headers=h
    )
    assert created.status_code == 201, created.text
    started = client.post(f"/api/v2/interviews/{created.json()['interview_id']}/start", headers=h)
    assert started.status_code == 200, started.text
    return started.json()


def _record(env, h, interview, wav=None):
    turn_id = interview["current_turn"]["turn_id"]
    with open(wav or env["wav"], "rb") as fh:
        return env["client"].post(
            f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/voice",
            files={"file": ("answer.wav", fh, "audio/wav")},
            headers=h,
        )


def _submit(env, h, interview, text, voice_session_id, key="voice-key-1"):
    turn_id = interview["current_turn"]["turn_id"]
    return env["client"].post(
        f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/answer",
        json={"answer_text": text, "voice_session_id": voice_session_id},
        headers={**h, "Idempotency-Key": key},
    )


def _session_count(db) -> int:
    with db.connection() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]


def test_schema_v9_columns(env):
    assert env["db"].get_schema_version() == CURRENT_SCHEMA_VERSION >= 9
    with env["db"].connection() as conn:
        assert env["db"]._has_column(conn, "audio_metrics", "communication_json")
        assert env["db"]._has_column(conn, "answers", "transcript_edited")


def test_voice_answer_round_trip_with_correction(env):
    _, h = _user(env["client"], "voice@example.com")
    interview = _started(env["client"], h)
    res = _record(env, h, interview)
    assert res.status_code == 201, res.text
    take = res.json()
    assert take["transcript"] == ANSWER
    comm = take["communication"]
    assert comm["filler_detection"] == "contextual_v1"
    assert comm["filler_words_breakdown"] == {"so": 1, "um": 1, "like": 1, "right": 1}
    assert comm["metric_states"]["pace"]["state"] == "assessed"
    assert comm["metric_states"]["audio_quality"]["state"] == "assessed"
    assert comm["transcript_confidence"]["mean_word_probability"] == 0.9

    corrected = ANSWER.replace("B-tree", "B+ tree")
    sub = _submit(env, h, interview, corrected, take["voice_session_id"])
    assert sub.status_code == 201, sub.text
    answer = sub.json()["turn"]["answer"]
    assert answer["input_mode"] == "voice"
    assert answer["transcript_edited"] is True
    assert answer["answer_text"] == corrected
    assert answer["communication"]["metric_states"]["fillers"]["state"] == "assessed"
    assert sub.json()["turn"]["evaluation"]["status"] == "pending"

    # Idempotent replay with the same key and text.
    again = _submit(env, h, interview, corrected, take["voice_session_id"])
    assert again.status_code == 200 and again.json()["replayed"] is True

    # Communication detail survives the round trip through the database.
    detail = SessionRepository(db=env["db"]).get_session(
        take["voice_session_id"], owner_id=_owner(env, h)
    )
    assert detail.audio_metrics.metric_states["pace"].state == "assessed"
    assert detail.audio_metrics.audio_quality is not None


def _owner(env, h):
    me = env["client"].get("/api/v1/auth/me", headers=h)
    assert me.status_code == 200, me.text
    return me.json()["user_id"]


def test_no_speech_stores_nothing_and_keeps_question_open(env):
    _, h = _user(env["client"], "silent@example.com")
    interview = _started(env["client"], h)
    env["fake"].text = ""
    res = _record(env, h, interview)
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "no_speech"
    assert "Nothing was saved" in res.json()["detail"]["message"]
    assert _session_count(env["db"]) == 0
    detail = env["client"].get(f"/api/v2/interviews/{interview['interview_id']}", headers=h)
    assert detail.json()["current_turn"]["status"] == "asked"


def test_transcription_unavailable_is_explicit(env):
    _, h = _user(env["client"], "down@example.com")
    interview = _started(env["client"], h)
    env["fake"].fail = True
    res = _record(env, h, interview)
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "transcription_unavailable"
    assert _session_count(env["db"]) == 0


def test_too_long_recording_is_rejected_before_transcription(env, monkeypatch):
    monkeypatch.setenv("VOICE_MAX_ANSWER_SECONDS", "10")
    _, h = _user(env["client"], "long@example.com")
    interview = _started(env["client"], h)
    res = _record(env, h, interview)
    assert res.status_code == 413
    assert res.json()["detail"]["code"] == "answer_too_long"
    assert env["fake"].calls == 0


def test_retake_replaces_unused_take_and_skip_cleans_up(env):
    _, h = _user(env["client"], "retake@example.com")
    interview = _started(env["client"], h)
    first = _record(env, h, interview).json()["voice_session_id"]
    second = _record(env, h, interview).json()["voice_session_id"]
    assert first != second and _session_count(env["db"]) == 1
    old = _submit(env, h, interview, ANSWER, first)
    assert old.status_code == 404
    assert old.json()["detail"]["code"] == "voice_recording_not_found"
    turn_id = interview["current_turn"]["turn_id"]
    skipped = env["client"].post(
        f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/skip", headers=h
    )
    assert skipped.status_code == 200, skipped.text
    assert _session_count(env["db"]) == 0


def test_voice_recording_is_owner_and_question_scoped(env):
    _, alice = _user(env["client"], "alice8@example.com")
    _, bob = _user(env["client"], "bob8@example.com")
    a_interview = _started(env["client"], alice)
    b_interview = _started(env["client"], bob)
    take = _record(env, alice, a_interview).json()["voice_session_id"]
    stolen = _submit(env, bob, b_interview, ANSWER, take, key="bob-key-1")
    assert stolen.status_code == 404
    assert _submit(env, alice, a_interview, ANSWER, take).status_code == 201


def test_deleting_interview_deletes_voice_recordings(env):
    _, h = _user(env["client"], "delete8@example.com")
    interview = _started(env["client"], h)
    take = _record(env, h, interview).json()["voice_session_id"]
    assert _submit(env, h, interview, ANSWER, take).status_code == 201
    assert _session_count(env["db"]) == 1
    res = env["client"].delete(f"/api/v2/interviews/{interview['interview_id']}", headers=h)
    assert res.status_code == 204
    assert _session_count(env["db"]) == 0


def test_text_answers_are_unchanged(env):
    _, h = _user(env["client"], "text8@example.com")
    interview = _started(env["client"], h)
    turn_id = interview["current_turn"]["turn_id"]
    res = env["client"].post(
        f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/answer",
        json={"answer_text": ANSWER},
        headers={**h, "Idempotency-Key": "text-key-1"},
    )
    assert res.status_code == 201
    answer = res.json()["turn"]["answer"]
    assert answer["input_mode"] == "text"
    assert answer["voice_session_id"] is None and answer["communication"] is None


def test_legacy_rows_report_legacy_filler_rules(env):
    repo = SessionRepository(db=env["db"])
    from app.models.session import SessionCreateRequest

    metrics = compute_audio_metrics(words=_words(ANSWER), total_audio_duration=12)
    repo.create_session(
        SessionCreateRequest(session_id="legacy1", transcript=ANSWER, audio_metrics=metrics),
        owner_id="local",
    )
    with env["db"].connection() as conn:
        conn.execute("UPDATE audio_metrics SET communication_json = '{}'")
    loaded = repo.get_session("legacy1", owner_id="local").audio_metrics
    assert loaded.filler_detection == "lexicon_v0"
    assert loaded.metric_states == {}


# ---------------------------------------------------------------- WebSocket protocol v2

FRAME = {
    "timestamp": 1.0,
    "nose_tip": {"x": 0.5, "y": 0.5},
    "left_iris": {"x": 0.49, "y": 0.4},
    "right_iris": {"x": 0.51, "y": 0.4},
}


@pytest.fixture
def ws_env(env):
    token_a, _ = _user(env["client"], "ws-a@example.com")
    token_b, _ = _user(env["client"], "ws-b@example.com")
    env["tokens"] = (token_a, token_b)
    return env


def _connect(env, token, **hello):
    ws = env["client"].websocket_connect("/api/v1/ws/practice?v=2&auth=message")
    sock = ws.__enter__()
    sock.send_json({"type": "auth", "token": token})
    assert sock.receive_json()["type"] == "auth_ok"
    sock.send_json({"type": "hello", "v": 2, **hello})
    return ws, sock


def test_v2_requires_hello(ws_env):
    with ws_env["client"].websocket_connect("/api/v1/ws/practice?v=2&auth=message") as sock:
        sock.send_json({"type": "auth", "token": ws_env["tokens"][0]})
        assert sock.receive_json()["type"] == "auth_ok"
        sock.send_json({"type": "ping"})
        closed = sock.receive_json()
        assert closed["type"] == "session.closed"
        assert closed["data"] == {"reason": "protocol_error", "code": "hello_required"}


def test_v2_envelope_sequencing_validation_and_idempotency(ws_env):
    ws, sock = _connect(ws_env, ws_env["tokens"][0])
    try:
        connected = sock.receive_json()
        assert connected["v"] == 2 and connected["seq"] == 1
        assert connected["type"] == "session.connected"
        assert connected["data"]["resume_token"]

        sock.send_json({"type": "ping", "id": "p1"})
        pong = sock.receive_json()
        assert pong["type"] == "pong" and pong["seq"] is None and pong["data"]["ref"] == "p1"

        sock.send_json({"type": "visual.frame", "id": "f1", "frame": FRAME})
        update = sock.receive_json()
        assert update["type"] == "metrics.update" and update["seq"] == 2

        sock.send_json({"type": "visual.frame", "id": "f1", "frame": FRAME})  # duplicate
        sock.send_json({"type": "audio.chunk", "data": "not base64!!", "id": "a1"})
        err = sock.receive_json()
        assert err["type"] == "error" and err["data"]["code"] == "invalid_audio"
        assert err["seq"] == 3  # the duplicate frame produced nothing

        sock.send_json({"type": "visual.frame"})
        bad = sock.receive_json()
        assert bad["data"]["code"] == "invalid_message"
        sock.send_json({"type": "nope"})
        assert sock.receive_json()["data"]["code"] == "unknown_type"

        sock.send_json({"type": "session.stop"})
        done = sock.receive_json()
        assert done["type"] == "session.completed"
        assert done["data"]["report"]["session_id"] == connected["data"]["session_id"]
    finally:
        ws.__exit__(None, None, None)
    assert len(ws_v2.registry) == 0


def test_v2_resume_replays_missed_events(ws_env):
    token = ws_env["tokens"][0]
    ws, sock = _connect(ws_env, token)
    connected = sock.receive_json()
    resume = connected["data"]["resume_token"]
    sock.send_json({"type": "visual.frame", "id": "f1", "frame": FRAME})
    assert sock.receive_json()["seq"] == 2
    ws.__exit__(None, None, None)  # network drop

    ws2, sock2 = _connect(ws_env, token, resume_token=resume, last_seq=1)
    try:
        replayed = sock2.receive_json()
        assert replayed["seq"] == 2 and replayed["type"] == "metrics.update"
        restored = sock2.receive_json()
        assert restored["type"] == "connection.restored"
        assert restored["data"]["replayed"] == 1 and restored["data"]["replay_complete"] is True
        assert restored["data"]["session_id"] == connected["data"]["session_id"]
        sock2.send_json({"type": "visual.frame", "id": "f1", "frame": FRAME})  # resent: ignored
        sock2.send_json({"type": "visual.frame", "id": "f2", "frame": FRAME})
        assert sock2.receive_json()["seq"] == 3
        sock2.send_json({"type": "session.stop"})
        assert sock2.receive_json()["type"] == "session.completed"
    finally:
        ws2.__exit__(None, None, None)


def test_v2_resume_is_owner_scoped(ws_env):
    token_a, token_b = ws_env["tokens"]
    ws, sock = _connect(ws_env, token_a)
    resume = sock.receive_json()["data"]["resume_token"]
    ws.__exit__(None, None, None)
    ws2, sock2 = _connect(ws_env, token_b, resume_token=resume, last_seq=0)
    try:
        failed = sock2.receive_json()
        assert failed["type"] == "connection.resume_failed"
        fresh = sock2.receive_json()
        assert fresh["type"] == "session.connected"
        assert fresh["data"]["resume_token"] != resume
    finally:
        ws2.__exit__(None, None, None)


def test_v2_heartbeat_and_idle_timeout(ws_env, monkeypatch):
    monkeypatch.setenv("WS_HEARTBEAT_SECONDS", "0.1")
    monkeypatch.setenv("WS_IDLE_TIMEOUT_SECONDS", "0.35")
    ws, sock = _connect(ws_env, ws_env["tokens"][0])
    try:
        assert sock.receive_json()["type"] == "session.connected"
        types = []
        while True:
            msg = sock.receive_json()
            types.append(msg["type"])
            if msg["type"] == "session.closed":
                assert msg["data"]["reason"] == "idle_timeout"
                break
        assert "connection.heartbeat" in types
    finally:
        ws.__exit__(None, None, None)


def test_v2_backpressure_signals_slow_down(ws_env, monkeypatch):
    monkeypatch.setenv("WS_QUEUE_SIZE", "4")
    original = ws_v2._handle

    async def slow_handle(conn, message):
        await asyncio.sleep(0.05)
        return await original(conn, message)

    monkeypatch.setattr(ws_v2, "_handle", slow_handle)
    ws, sock = _connect(ws_env, ws_env["tokens"][0])
    try:
        assert sock.receive_json()["type"] == "session.connected"
        for i in range(8):
            sock.send_json({"type": "visual.frame", "id": f"f{i}", "frame": FRAME})
        seen = []
        while len([t for t in seen if t == "metrics.update"]) < 8:
            seen.append(sock.receive_json()["type"])
        assert "connection.slow_down" in seen
        assert "connection.flow_resumed" in seen
    finally:
        ws.__exit__(None, None, None)


def test_v1_protocol_is_unchanged(ws_env):
    with ws_env["client"].websocket_connect("/api/v1/ws/practice?auth=message") as sock:
        sock.send_json({"type": "auth", "token": ws_env["tokens"][0]})
        assert sock.receive_json()["type"] == "auth_ok"
        ready = sock.receive_json()
        assert ready["type"] == "stream_ready" and "v" not in ready


def test_outbox_replay_reports_gaps():
    box = ws_v2.Outbox(capacity=3)
    for i in range(5):
        box.make("metrics.update", {"i": i})
    events, complete = box.since(0)
    assert [e["seq"] for e in events] == [3, 4, 5] and complete is False
    events, complete = box.since(3)
    assert [e["seq"] for e in events] == [4, 5] and complete is True
    assert box.since(5) == ([], True)
