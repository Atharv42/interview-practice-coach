"""WP3 interview domain: state machine, idempotent answers, optimistic locking, jobs, isolation."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_user_repo
from app.api.interviews import get_interview_repo
from app.interview.evaluator import INTERIM_RUBRIC_VERSION
from app.interview.jobs import EvaluationJobRunner
from app.interview.questions import plan_questions
from app.interview.repository import InterviewRepository, JobRepository, VersionConflictError
from app.main import app
from app.pipeline.question_bank import QUESTION_REGISTRY
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.user_repository import UserRepository

ANSWER = (
    "In my previous role our checkout API was timing out. I profiled the slow queries, added an "
    "index and a cache, and p95 latency dropped by 40 percent within two sprints."
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "interviews.db"
    monkeypatch.setenv("PRACTICE_COACH_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPLOAD_TEMP_DIR", str(tmp_path / "up"))
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("AUTH_SECRET", "unit-test-signing-secret")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_ACCESS", "false")
    monkeypatch.setenv("ALLOW_OPEN_REGISTRATION", "true")
    monkeypatch.delenv("BETA_ACCESS_TOKEN", raising=False)
    reset_database()
    db = Database(db_path=str(db_path))
    repo = InterviewRepository(db=db)
    app.dependency_overrides[get_user_repo] = lambda: UserRepository(db=db)
    app.dependency_overrides[get_interview_repo] = lambda: repo
    with TestClient(app) as client:
        yield {"client": client, "db": db, "repo": repo, "monkeypatch": monkeypatch}
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def _user(client, email: str) -> dict[str, str]:
    res = client.post("/api/v1/auth/register", json={"email": email, "password": "Password123!"})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _create(client, headers, **overrides):
    body = {"role_title": "Backend Engineer", "interview_type": "mixed", "question_count": 2}
    body.update(overrides)
    res = client.post("/api/v2/interviews", json=body, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()


def _start(client, headers, interview_id):
    res = client.post(f"/api/v2/interviews/{interview_id}/start", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _answer(client, headers, interview, key="answer-key-0001", text=ANSWER, **body):
    turn_id = interview["current_turn"]["turn_id"]
    return client.post(
        f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/answer",
        json={"answer_text": text, **body},
        headers={**headers, "Idempotency-Key": key},
    )


def test_schema_v5_creates_interview_tables(env):
    assert env["db"].get_schema_version() == CURRENT_SCHEMA_VERSION >= 5
    with env["db"].connection() as conn:
        for table in ("interviews", "interview_turns", "answers", "evaluations", "jobs"):
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()


def test_full_text_interview_happy_path(env):
    c = env["client"]
    h = _user(c, "alice@example.com")
    # Fixed order: this test covers the linear state machine; adaptive flow is in WP7 tests.
    created = _create(c, h, adaptive=False)
    assert created["status"] == "draft" and created["planned_question_count"] == 2
    assert created["turns"] == [] and created["current_turn"] is None

    active = _start(c, h, created["interview_id"])
    assert active["status"] == "active" and active["current_turn_index"] == 0
    assert active["current_turn"]["provenance"] == "approved_bank"

    res = _answer(c, h, active)
    assert res.status_code == 201, res.text
    assert res.json()["replayed"] is False

    # Inline kick ran the evaluation job after the response (TestClient runs background tasks).
    detail = c.get(f"/api/v2/interviews/{created['interview_id']}", headers=h).json()
    evaluation = detail["turns"][0]["evaluation"]
    assert evaluation["status"] == "completed" and evaluation["version"] == 1
    assert evaluation["rubric_version"] == INTERIM_RUBRIC_VERSION
    assert evaluation["result"]["is_verified_scoring"] is False
    assert evaluation["evaluator"] == "rule_based_beta"
    assert detail["pending_evaluations"] == 0

    nxt = c.post(f"/api/v2/interviews/{created['interview_id']}/next", headers=h).json()
    assert nxt["current_turn_index"] == 1 and nxt["current_turn"]["turn_index"] == 1
    assert _answer(c, h, nxt, key="answer-key-0002").status_code == 201
    done = c.post(f"/api/v2/interviews/{created['interview_id']}/next", headers=h).json()
    assert done["status"] == "completed" and done["ended_at"] and done["current_turn"] is None
    assert done["answered_count"] == 2

    listing = c.get("/api/v2/interviews", headers=h).json()
    assert listing["total"] == 1 and listing["interviews"][0]["status"] == "completed"


def test_answer_submission_is_idempotent(env):
    c, repo = env["client"], env["repo"]
    h = _user(c, "idem@example.com")
    interview = _start(c, h, _create(c, h)["interview_id"])

    first = _answer(c, h, interview, key="same-key-123")
    replay = _answer(c, h, interview, key="same-key-123")
    assert first.status_code == 201 and replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert (
        replay.json()["turn"]["answer"]["answer_id"] == first.json()["turn"]["answer"]["answer_id"]
    )
    with repo.db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM answers").fetchone()["n"] == 1
        assert conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 1

    reused = _answer(c, h, interview, key="same-key-123", text="A different answer entirely.")
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "idempotency_key_reused"

    second_key = _answer(c, h, interview, key="another-key-456")
    assert second_key.status_code == 409 and second_key.json()["detail"]["code"] == "turn_not_open"

    turn_id = interview["current_turn"]["turn_id"]
    missing = c.post(
        f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/answer",
        json={"answer_text": ANSWER},
        headers=h,
    )
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "idempotency_key_required"


def test_optimistic_locking(env):
    c, repo = env["client"], env["repo"]
    h = _user(c, "lock@example.com")
    created = _create(c, h)
    stale = c.post(
        f"/api/v2/interviews/{created['interview_id']}/start",
        json={"expected_version": created["version"] + 5},
        headers=h,
    )
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "version_conflict"

    ok = c.post(
        f"/api/v2/interviews/{created['interview_id']}/start",
        json={"expected_version": created["version"]},
        headers=h,
    )
    assert ok.status_code == 200 and ok.json()["version"] == created["version"] + 1

    # A writer holding an old snapshot loses the compare-and-swap.
    owner = _owner_of(repo, created["interview_id"])
    snapshot = repo.get_interview(owner, created["interview_id"])
    with repo.db.connection() as conn:
        InterviewRepository.cas_update(conn, snapshot)
    with pytest.raises(VersionConflictError), repo.db.connection() as conn:
        InterviewRepository.cas_update(conn, snapshot)


def _owner_of(repo: InterviewRepository, interview_id: str) -> str:
    with repo.db.connection() as conn:
        return conn.execute(
            "SELECT owner_id FROM interviews WHERE interview_id = ?", (interview_id,)
        ).fetchone()["owner_id"]


def test_state_machine_guards(env):
    c = env["client"]
    h = _user(c, "sm@example.com")
    draft = _create(c, h)
    iid = draft["interview_id"]

    assert c.post(f"/api/v2/interviews/{iid}/complete", headers=h).status_code == 409
    assert c.post(f"/api/v2/interviews/{iid}/next", headers=h).status_code == 409
    active = _start(c, h, iid)
    assert c.post(f"/api/v2/interviews/{iid}/start", headers=h).status_code == 409

    blocked = c.post(f"/api/v2/interviews/{iid}/next", headers=h)
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "current_turn_open"

    turn_id = active["current_turn"]["turn_id"]
    skipped = c.post(f"/api/v2/interviews/{iid}/turns/{turn_id}/skip", headers=h)
    assert skipped.status_code == 200 and skipped.json()["turns"][0]["status"] == "skipped"
    moved = c.post(f"/api/v2/interviews/{iid}/next", headers=h).json()
    assert moved["current_turn_index"] == 1

    ended = c.post(f"/api/v2/interviews/{iid}/complete", headers=h).json()
    assert ended["status"] == "completed"
    assert [t["status"] for t in ended["turns"]] == ["skipped", "skipped"]
    late = _answer(c, h, moved, key="late-key-0001")
    assert late.status_code == 409 and late.json()["detail"]["code"] == "interview_not_active"
    assert c.post(f"/api/v2/interviews/{iid}/abandon", headers=h).status_code == 409

    other = _create(c, h)
    abandoned = c.post(f"/api/v2/interviews/{other['interview_id']}/abandon", headers=h)
    assert abandoned.status_code == 200 and abandoned.json()["status"] == "abandoned"


def test_owner_isolation(env):
    c = env["client"]
    alice = _user(c, "alice2@example.com")
    bob = _user(c, "bob2@example.com")
    interview = _start(c, alice, _create(c, alice)["interview_id"])
    iid = interview["interview_id"]

    assert c.get(f"/api/v2/interviews/{iid}", headers=bob).status_code == 404
    assert c.post(f"/api/v2/interviews/{iid}/next", headers=bob).status_code == 404
    assert _answer(c, bob, interview, key="bob-key-0001").status_code == 404
    assert c.delete(f"/api/v2/interviews/{iid}", headers=bob).status_code == 404
    assert c.get("/api/v2/interviews", headers=bob).json()["total"] == 0
    assert c.get("/api/v2/interviews").status_code == 401

    answered = _answer(c, alice, interview)
    answer_id = answered.json()["turn"]["answer"]["answer_id"]
    retry = c.post(f"/api/v2/interviews/answers/{answer_id}/evaluation/retry", headers=bob)
    assert retry.status_code == 404


def test_evaluation_stays_pending_until_job_runs(env):
    c, repo = env["client"], env["repo"]
    env["monkeypatch"].setenv("EVALUATION_KICK_INLINE", "false")
    h = _user(c, "pending@example.com")
    interview = _start(c, h, _create(c, h)["interview_id"])
    res = _answer(c, h, interview)
    assert res.json()["turn"]["evaluation"]["status"] == "pending"
    detail = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    assert detail["pending_evaluations"] == 1
    assert detail["turns"][0]["evaluation"]["result"] is None

    # The candidate can move on while evaluation is pending.
    assert (
        c.post(f"/api/v2/interviews/{interview['interview_id']}/next", headers=h).status_code == 200
    )

    assert EvaluationJobRunner(repo.db).run_due() == 1
    detail = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    assert detail["turns"][0]["evaluation"]["status"] == "completed"
    assert EvaluationJobRunner(repo.db).run_due() == 0


def test_failed_evaluation_is_never_fabricated_and_can_be_retried(env):
    c, repo = env["client"], env["repo"]
    env["monkeypatch"].setenv("EVALUATION_KICK_INLINE", "false")
    h = _user(c, "fail@example.com")
    interview = _start(c, h, _create(c, h)["interview_id"])
    answer_id = _answer(c, h, interview).json()["turn"]["answer"]["answer_id"]

    def broken(ctx):
        raise RuntimeError("provider down")

    runner = EvaluationJobRunner(repo.db, evaluator=broken)
    job_id = JobRepository(repo.db).due_job_ids()[0]
    for _ in range(3):  # max_attempts = 3; claim ignores run_after so the test need not wait
        assert runner.run_job(job_id)
        job = JobRepository(repo.db).get(job_id)
        if job["status"] == "failed":
            break
    assert JobRepository(repo.db).get(job_id)["status"] == "failed"

    detail = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    evaluation = detail["turns"][0]["evaluation"]
    assert evaluation["status"] == "failed" and evaluation["result"] is None
    assert evaluation["error_code"] == "RuntimeError"

    retry_url = f"/api/v2/interviews/answers/{answer_id}/evaluation/retry"
    retried = c.post(retry_url, headers=h).json()
    assert retried["version"] == 2 and retried["status"] == "pending"
    again = c.post(retry_url, headers=h).json()  # idempotent while pending
    assert again["evaluation_id"] == retried["evaluation_id"]

    assert EvaluationJobRunner(repo.db).run_due() == 1
    final = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    assert final["turns"][0]["evaluation"]["version"] == 2
    assert final["turns"][0]["evaluation"]["status"] == "completed"
    assert c.post(retry_url, headers=h).status_code == 409


def test_job_claim_is_exclusive_and_stale_jobs_requeue(env):
    c, repo = env["client"], env["repo"]
    env["monkeypatch"].setenv("EVALUATION_KICK_INLINE", "false")
    h = _user(c, "jobs@example.com")
    _answer(c, h, _start(c, h, _create(c, h)["interview_id"]))
    jobs = JobRepository(repo.db)
    job_id = jobs.due_job_ids()[0]
    assert jobs.claim(job_id) is not None
    assert jobs.claim(job_id) is None  # second claimer loses

    old = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    with repo.db.connection() as conn:
        conn.execute("UPDATE jobs SET locked_at = ? WHERE job_id = ?", (old, job_id))
    assert jobs.requeue_stale_running(older_than_seconds=60) == 1
    assert jobs.get(job_id)["status"] == "pending"


def test_delete_interview_removes_data_and_cancels_jobs(env):
    c, repo = env["client"], env["repo"]
    env["monkeypatch"].setenv("EVALUATION_KICK_INLINE", "false")
    h = _user(c, "del@example.com")
    interview = _start(c, h, _create(c, h)["interview_id"])
    _answer(c, h, interview)
    iid = interview["interview_id"]
    assert c.delete(f"/api/v2/interviews/{iid}", headers=h).status_code == 204
    assert c.get(f"/api/v2/interviews/{iid}", headers=h).status_code == 404
    with repo.db.connection() as conn:
        for table in ("interview_turns", "answers", "evaluations"):
            assert conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] == 0
        assert conn.execute("SELECT status FROM jobs").fetchone()["status"] == "cancelled"
    assert EvaluationJobRunner(repo.db).run_due() == 0


def test_question_plan_is_deterministic_and_respects_setup():
    a = plan_questions("mixed", "senior", 4, "seed-1")
    b = plan_questions("mixed", "senior", 4, "seed-1")
    assert a == b and len(a) == 4
    assert len({q["category"] for q in a}) == 4  # mixed interleaves categories
    assert all(q["provenance"] == "approved_bank" for q in a)

    technical = plan_questions("technical", "junior", 10, "seed-2")
    assert {q["category"] for q in technical} == {"technical"}
    assert technical[0]["difficulty"] == "junior"  # closest difficulty first
    assert len(technical) < 10  # never invents questions beyond the approved bank


def test_validation_rejects_bad_setup(env):
    c = env["client"]
    h = _user(c, "val@example.com")
    missing_role = c.post("/api/v2/interviews", json={}, headers=h)
    assert missing_role.status_code == 400
    assert missing_role.json()["detail"]["code"] == "role_required"
    bad = {"role_title": "x", "interview_type": "mixed"}
    assert c.post("/api/v2/interviews", json=bad, headers=h).status_code == 422
    too_many = {"role_title": "Engineer", "question_count": 50}
    assert c.post("/api/v2/interviews", json=too_many, headers=h).status_code == 422


def test_v4_database_upgrades_to_latest(tmp_path):
    path = tmp_path / "v4.db"
    Database(db_path=str(path)).close()
    raw = sqlite3.connect(path)
    raw.execute("DELETE FROM schema_migrations WHERE version >= 5")
    for table in (
        "jobs",
        "evaluations",
        "answers",
        "interview_turns",
        "interviews",
        "resume_fields",
        "resumes",
        "job_contexts",
        "candidate_profiles",
        "questions",
    ):
        raw.execute(f"DROP TABLE {table}")
    raw.commit()
    raw.close()
    db = Database(db_path=str(path))
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION
    with db.connection() as conn:
        conn.execute("SELECT COUNT(*) FROM interviews").fetchone()
        seeded = conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"]
    assert seeded == len(QUESTION_REGISTRY)
    db.close()


def test_migration_script_copies_interview_tables(tmp_path):
    from app.interview.models import CreateInterviewRequest
    from app.interview.service import InterviewService
    from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_target

    src_db = Database(db_path=str(tmp_path / "src.db"))
    service = InterviewService(InterviewRepository(src_db))
    created = service.create("usr_x", CreateInterviewRequest(role_title="Data Engineer"))
    started = service.start("usr_x", created.interview_id, None)
    service.submit_answer(
        "usr_x", created.interview_id, started.current_turn.turn_id, ANSWER, "mig-key-0001", None
    )
    src_db.close()

    target = Database(db_path=str(tmp_path / "dst.db"))
    try:
        dry = migrate_sqlite_to_target(str(tmp_path / "src.db"), target, dry_run=True)
        assert dry["interviews"] == 1 and dry["answers"] == 1 and dry["jobs"] == 1
        migrate_sqlite_to_target(str(tmp_path / "src.db"), target)
        migrate_sqlite_to_target(str(tmp_path / "src.db"), target)  # idempotent
        copied = InterviewService(InterviewRepository(target)).detail("usr_x", created.interview_id)
        assert copied.turns[0].answer is not None
        assert copied.turns[0].evaluation.status == "pending"
    finally:
        target.close()


def test_cors_preflight_allows_idempotency_key_header(env):
    # Browsers preflight the answer POST because of the custom header; a 400 here
    # means the UI can never submit an answer.
    res = env["client"].options(
        "/api/v2/interviews/int_x/turns/turn_x/answer",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,idempotency-key",
        },
    )
    assert res.status_code == 200
    allowed = res.headers.get("access-control-allow-headers", "").lower()
    assert "idempotency-key" in allowed
