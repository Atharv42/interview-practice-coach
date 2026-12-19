"""WP9: consent-gated professional presentation observations (no gaze), aggregation states,
storage with practice sessions and voice answers, withdrawal/erase, and score independence."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.auth import get_user_repo
from app.api.interviews import get_interview_repo, get_voice_transcriber
from app.api.presentation import get_consent_repo
from app.api.sessions import get_session_repo
from app.interview.jobs import EvaluationJobRunner
from app.interview.repository import InterviewRepository
from app.main import app
from app.pipeline.coaching_engine import generate_delivery_advice
from app.presentation.aggregate import aggregate_presentation
from app.presentation.consent import POLICY_VERSION, ConsentRepository
from app.presentation.models import (
    CATEGORY_LABEL,
    PresentationSubmission,
    PresentationWindow,
)
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.session_repository import SessionRepository
from app.storage.user_repository import UserRepository
from tests.test_wp8_voice_ws import ANSWER, FakeTranscriber, _tone, _write_wav


def _win(i: float, **kw) -> dict:
    base = {
        "t_start": i * 2.0,
        "t_end": i * 2.0 + 2.0,
        "frames": 10,
        "face_frames": 10,
        "pose_frames": 10,
        "yaw_deg": 4.0,
        "pitch_deg": -3.0,
        "roll_deg": 1.0,
        "face_cx": 0.5,
        "face_cy": 0.42,
        "face_height": 0.32,
        "head_motion": 0.03,
        "hands_visible_frames": 0,
        "wrist_speed": None,
    }
    base.update(kw)
    return base


def _submission(windows: list[dict], consent_id: str = "pc_test") -> PresentationSubmission:
    return PresentationSubmission.model_validate(
        {
            "consent_id": consent_id,
            "windows": windows,
            "analyzer": {"engine": "mediapipe-tasks-vision", "version": "1.5.0"},
        }
    )


def _dims(assessment) -> dict:
    return {d.key: d for d in assessment.dimensions}


# ---------------------------------------------------------------- aggregation


def test_well_presented_recording_is_assessed_within_typical_ranges():
    result = aggregate_presentation(_submission([_win(i) for i in range(15)]), POLICY_VERSION)
    assert result.state == "assessed"
    assert result.category == CATEGORY_LABEL
    assert result.affects_semantic_scores is False
    dims = _dims(result)
    assert set(dims) == {"framing", "head_orientation", "stability", "hands"}
    for key in ("framing", "head_orientation", "stability"):
        assert dims[key].level == "within_typical_range", key
    assert dims["hands"].level == "mostly_out_of_view"
    assert dims["framing"].uncertainty == "low"
    assert "gaze" in result.disclaimer.lower()  # states that gaze is NOT measured
    assert all("eye contact" not in o.lower() for o in result.observations)


def test_turned_head_and_poor_framing_are_described_not_penalised():
    windows = [
        _win(i, yaw_deg=35.0, face_cx=0.85, face_height=0.08, head_motion=0.25) for i in range(12)
    ]
    dims = _dims(aggregate_presentation(_submission(windows)))
    assert dims["head_orientation"].level == "worth_reviewing"
    assert "not counted against you" in dims["head_orientation"].observation
    assert dims["framing"].level == "worth_reviewing"
    assert "closer" in dims["framing"].observation
    assert dims["stability"].level == "worth_reviewing"


def test_hands_are_descriptive_or_not_assessed_without_pose():
    moving = [_win(i, hands_visible_frames=8, wrist_speed=0.3) for i in range(10)]
    assert _dims(aggregate_presentation(_submission(moving)))["hands"].level == "moderate"
    no_pose = [_win(i, pose_frames=0) for i in range(10)]
    hands = _dims(aggregate_presentation(_submission(no_pose)))["hands"]
    assert hands.state == "not_assessed" and hands.reason == "pose_not_tracked"


@pytest.mark.parametrize(
    ("windows", "reason"),
    [
        ([], "insufficient_sample"),
        ([_win(i) for i in range(3)], "insufficient_sample"),  # 6 s < 10 s
        ([_win(i, face_frames=4) for i in range(8)], "face_not_visible"),
        ([_win(i, face_frames=2) for i in range(8)], "low_tracking_quality"),
        ([_win(i, face_frames=0) for i in range(8)], "face_not_visible"),
    ],
)
def test_not_assessed_states(windows, reason):
    result = aggregate_presentation(_submission(windows))
    assert result.state == "not_assessed"
    assert result.reason == reason
    assert result.dimensions == [] and result.message


def test_patchy_tracking_raises_uncertainty():
    windows = [_win(i, face_frames=6) for i in range(6)]
    result = aggregate_presentation(_submission(windows))
    assert result.state == "assessed"
    assert _dims(result)["framing"].uncertainty == "high"
    assert any("rough indications" in o for o in result.observations)


@pytest.mark.parametrize(
    "bad",
    [
        {"t_end": 0.0},  # end before start
        {"t_end": 30.0},  # window longer than 10 s
        {"face_frames": 11},  # more tracked than sampled
        {"hands_visible_frames": 11},
        {"yaw_deg": 120.0},
        {"gaze_x": 0.5},  # unknown fields (e.g. raw landmarks or gaze) are rejected
    ],
)
def test_window_validation(bad):
    with pytest.raises(ValidationError):
        PresentationWindow.model_validate({**_win(1), **bad})


def test_presentation_advice_never_uses_gaze():
    assessed = aggregate_presentation(_submission([_win(i, yaw_deg=40) for i in range(10)]))
    advice = generate_delivery_advice(None, None, assessed).visual_feedback
    assert "head was oriented" in advice and "gaze" not in advice.lower()
    off = generate_delivery_advice(None, None, None).visual_feedback
    assert off.startswith(CATEGORY_LABEL) and "not assessed" in off


# ---------------------------------------------------------------- API


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "wp9.db"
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
    app.dependency_overrides[get_consent_repo] = lambda: ConsentRepository(db=db)
    app.dependency_overrides[get_voice_transcriber] = lambda: fake
    wav = _write_wav(tmp_path / "answer.wav", _tone(seconds=12.0))
    with TestClient(app) as client:
        yield {"client": client, "db": db, "repo": repo, "wav": wav}
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def _user(client, email):
    res = client.post("/api/v1/auth/register", json={"email": email, "password": "Password123!"})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _consent(client, h, context="practice", interview_id=None, version=POLICY_VERSION):
    return client.post(
        "/api/v2/presentation/consents",
        json={
            "policy_version": version,
            "context": context,
            "interview_id": interview_id,
            "accepted": True,
        },
        headers=h,
    )


def _save_practice(client, h, presentation=None, sid="sess_wp9"):
    body = {"session_id": sid, "title": "Practice", "transcript": "hello there"}
    if presentation is not None:
        body["presentation"] = presentation
    res = client.post("/api/v1/sessions", json=body, headers=h)
    assert res.status_code == 201, res.text
    return res.json()


def _payload(consent_id, n=12, **kw):
    return {"consent_id": consent_id, "windows": [_win(i, **kw) for i in range(n)]}


def test_schema_v10(env):
    assert env["db"].get_schema_version() == CURRENT_SCHEMA_VERSION >= 10
    with env["db"].connection() as conn:
        assert env["db"]._has_column(conn, "sessions", "presentation_json")
        assert env["db"]._has_column(conn, "presentation_consents", "policy_version")


def test_policy_and_consent_lifecycle(env):
    c = env["client"]
    h = _user(c, "consent@example.com")
    policy = c.get("/api/v2/presentation/policy", headers=h).json()
    assert policy["policy_version"] == POLICY_VERSION
    assert policy["category"] == CATEGORY_LABEL
    assert any("never uploaded" in line for line in policy["summary"])

    stale = _consent(c, h, version="2020-01-01.v0")
    assert stale.status_code == 422 and stale.json()["detail"]["code"] == "policy_version_mismatch"
    not_ticked = c.post(
        "/api/v2/presentation/consents",
        json={"policy_version": POLICY_VERSION, "context": "practice", "accepted": False},
        headers=h,
    )
    assert not_ticked.status_code == 422
    missing = _consent(c, h, context="interview", interview_id="iv_missing")
    assert missing.status_code == 404

    granted = _consent(c, h)
    assert granted.status_code == 201, granted.text
    consent = granted.json()
    assert consent["active"] is True and consent["withdrawn_at"] is None
    listed = c.get("/api/v2/presentation/consents", headers=h).json()
    assert [x["consent_id"] for x in listed] == [consent["consent_id"]]

    other = _user(c, "other@example.com")
    assert c.get("/api/v2/presentation/consents", headers=other).json() == []
    stolen = c.delete(f"/api/v2/presentation/consents/{consent['consent_id']}", headers=other)
    assert stolen.status_code == 404


def test_practice_session_stores_only_consented_aggregates(env):
    c = env["client"]
    h = _user(c, "practice9@example.com")
    consent_id = _consent(c, h).json()["consent_id"]

    saved = _save_practice(c, h, _payload(consent_id))
    assert saved["presentation"]["state"] == "assessed"
    assert saved["presentation"]["consent_id"] == consent_id
    detail = c.get("/api/v1/sessions/sess_wp9", headers=h).json()
    assert detail["presentation"]["state"] == "assessed"
    assert {d["key"] for d in detail["presentation"]["dimensions"]} >= {"framing", "stability"}
    with env["db"].connection() as conn:
        raw = conn.execute("SELECT presentation_json FROM sessions").fetchone()[0]
    assert '"windows"' in raw and "t_start" not in raw  # windows are not stored, only aggregates

    off = _save_practice(c, h, None, sid="sess_off")
    assert off["presentation"]["state"] == "not_assessed"
    assert off["presentation"]["reason"] == "camera_off"


def test_missing_foreign_or_withdrawn_consent_discards_windows(env):
    c = env["client"]
    alice = _user(c, "alice9@example.com")
    bob = _user(c, "bob9@example.com")
    bob_consent = _consent(c, bob).json()["consent_id"]

    unknown = _save_practice(c, alice, _payload("pc_unknown_id"), sid="s1")
    assert unknown["presentation"]["reason"] == "consent_missing"
    assert unknown["presentation"]["dimensions"] == []
    foreign = _save_practice(c, alice, _payload(bob_consent), sid="s2")
    assert foreign["presentation"]["reason"] == "consent_missing"

    alice_consent = _consent(c, alice).json()["consent_id"]
    c.delete(f"/api/v2/presentation/consents/{alice_consent}", headers=alice)
    withdrawn = _save_practice(c, alice, _payload(alice_consent), sid="s3")
    assert withdrawn["presentation"]["reason"] == "consent_withdrawn"


def test_withdraw_with_erase_clears_saved_summaries(env):
    c = env["client"]
    h = _user(c, "erase9@example.com")
    consent_id = _consent(c, h).json()["consent_id"]
    _save_practice(c, h, _payload(consent_id), sid="e1")
    _save_practice(c, h, _payload(consent_id), sid="e2")
    res = c.delete(f"/api/v2/presentation/consents/{consent_id}?erase=true", headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["erased_records"] == 2
    assert res.json()["consent"]["active"] is False
    for sid in ("e1", "e2"):
        p = c.get(f"/api/v1/sessions/{sid}", headers=h).json()["presentation"]
        assert p["state"] == "not_assessed" and p["reason"] == "consent_withdrawn"
        assert p["dimensions"] == []


def _started(client, h):
    created = client.post(
        "/api/v2/interviews", json={"role_title": "Backend Engineer", "adaptive": False}, headers=h
    )
    iid = created.json()["interview_id"]
    return client.post(f"/api/v2/interviews/{iid}/start", headers=h).json()


def _voice(env, h, interview, presentation=None):
    turn_id = interview["current_turn"]["turn_id"]
    data = {"language": "en"}
    if presentation is not None:
        data["presentation"] = json.dumps(presentation)
    with open(env["wav"], "rb") as fh:
        return env["client"].post(
            f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/voice",
            files={"file": ("answer.wav", fh, "audio/wav")},
            data=data,
            headers=h,
        )


def _answer(env, h, interview, voice_session_id, key):
    turn_id = interview["current_turn"]["turn_id"]
    return env["client"].post(
        f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/answer",
        json={"answer_text": ANSWER, "voice_session_id": voice_session_id},
        headers={**h, "Idempotency-Key": key},
    )


def test_voice_answer_carries_interview_scoped_presentation(env):
    c = env["client"]
    h = _user(c, "voice9@example.com")
    interview = _started(c, h)
    iid = interview["interview_id"]

    practice_consent = _consent(c, h).json()["consent_id"]
    wrong_scope = _voice(env, h, interview, _payload(practice_consent))
    assert wrong_scope.status_code == 201, wrong_scope.text
    assert wrong_scope.json()["presentation"]["reason"] == "consent_missing"

    consent_id = _consent(c, h, context="interview", interview_id=iid).json()["consent_id"]
    take = _voice(env, h, interview, _payload(consent_id, yaw_deg=30.0)).json()
    assert take["presentation"]["state"] == "assessed"
    sub = _answer(env, h, interview, take["voice_session_id"], "wp9-voice-1")
    assert sub.status_code == 201, sub.text
    answer = sub.json()["turn"]["answer"]
    assert answer["presentation"]["state"] == "assessed"
    assert answer["presentation"]["affects_semantic_scores"] is False

    malformed = _voice(env, h, sub_interview(c, h, iid), {"consent_id": consent_id, "x": 1})
    assert malformed.status_code == 422
    assert malformed.json()["detail"]["code"] == "invalid_presentation"

    assert c.delete(f"/api/v2/interviews/{iid}", headers=h).status_code == 204
    assert c.get("/api/v2/presentation/consents", headers=h).json()[0]["context"] == "practice"


def sub_interview(client, h, iid):
    return client.get(f"/api/v2/interviews/{iid}", headers=h).json()


def test_presentation_never_changes_semantic_scores(env):
    """Same answer, opposite presentation: the rubric evaluation result is identical."""
    c = env["client"]
    results = []
    for n, yaw in enumerate((0.0, 45.0)):
        h = _user(c, f"score{n}@example.com")
        interview = _started(c, h)
        iid = interview["interview_id"]
        consent_id = _consent(c, h, context="interview", interview_id=iid).json()["consent_id"]
        poor = {"yaw_deg": yaw, "face_cx": 0.9 if yaw else 0.5, "head_motion": 0.3 if yaw else 0.02}
        take = _voice(env, h, interview, _payload(consent_id, **poor)).json()
        assert (
            _answer(env, h, interview, take["voice_session_id"], f"score-key-{n}").status_code
            == 201
        )
        assert EvaluationJobRunner(env["db"]).run_due() == 1
        turn = sub_interview(c, h, iid)["turns"][0]
        assert turn["evaluation"]["status"] == "completed", turn["evaluation"]
        result = dict(turn["evaluation"]["result"])
        for volatile in ("evaluated_at", "latency_ms", "duration_ms"):
            result.pop(volatile, None)
        results.append(result)
    assert results[0] == results[1]
    assert "presentation" not in json.dumps(results[0]).lower()


def test_attach_to_saved_practice_recording_once(env):
    c = env["client"]
    h = _user(c, "attach9@example.com")
    consent_id = _consent(c, h).json()["consent_id"]
    _save_practice(c, h, None, sid="live1")
    res = c.post("/api/v2/presentation/sessions/live1", json=_payload(consent_id), headers=h)
    assert res.status_code == 201, res.text
    assert res.json()["state"] == "assessed"
    detail = c.get("/api/v1/sessions/live1", headers=h).json()
    assert detail["presentation"]["state"] == "assessed"
    again = c.post("/api/v2/presentation/sessions/live1", json=_payload(consent_id), headers=h)
    assert again.status_code == 409
    other = _user(c, "attach-other@example.com")
    stolen = c.post("/api/v2/presentation/sessions/live1", json=_payload(consent_id), headers=other)
    assert stolen.status_code == 404
