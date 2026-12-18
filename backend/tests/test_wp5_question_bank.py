"""WP5: DB-backed question bank, grounded generation, dedup, fallback and interview planning."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_user_repo
from app.api.interviews import get_interview_repo
from app.api.job_contexts import get_job_context_repo
from app.api.profile import get_profile_repo
from app.api.questions_v2 import get_question_llm_factory, get_question_repo
from app.api.resumes import get_llm_router_factory, get_resume_repo
from app.interview.repository import InterviewRepository
from app.jobctx.repository import JobContextRepository
from app.llm.base import LLMExhaustedError, LLMResponse
from app.main import app
from app.pipeline.question_bank import QUESTION_REGISTRY
from app.profile.repository import ProfileRepository
from app.questions.generator import DraftQuestion, GenerationContext, check_draft
from app.questions.repository import QuestionRepository
from app.questions.text import duplicate_of
from app.resume.repository import ResumeRepository
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.user_repository import UserRepository
from tests.resume_fixtures import make_pdf

JD = """Senior Backend Engineer

About us
We run the largest grocery delivery network in Gujarat.

Responsibilities
- Design and build REST APIs for order management
- Own reliability of payment services

Requirements
- 5+ years of backend development with Python
- Strong PostgreSQL and Docker experience

Nice to have
- Kafka
"""

GOOD = {
    "text": "How would you design idempotent REST APIs for order management in PostgreSQL?",
    "question_type": "technical",
    "difficulty": "senior",
    "skills": ["PostgreSQL", "REST API", "Rust"],
    "competencies": ["technical_depth"],
    "expected_concepts": ["idempotency keys", "unique constraints", "retries"],
    "context_hint": "Cover keys, constraints and retry semantics.",
}
GOOD_2 = {
    "text": "Tell me about a time you improved the reliability of a payment service.",
    "question_type": "behavioral",
    "skills": [],
    "context_hint": "Use STAR.",
}


class FakeRouter:
    def __init__(self, data=None, error: Exception | None = None, configured: bool = True):
        self.data = data or {}
        self.error = error
        self.configured = configured
        self.requests = []

    @property
    def is_configured(self) -> bool:  # same shape as LLMRouter.is_configured
        return self.configured

    def generate_structured(self, request, schema):
        self.requests.append(request)
        if self.error:
            raise self.error
        return schema.model_validate(self.data), LLMResponse(
            text="{}", provider="fake", model="fake-1"
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "wp5.db"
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
    state = {"router": FakeRouter(configured=False)}
    app.dependency_overrides[get_user_repo] = lambda: UserRepository(db=db)
    app.dependency_overrides[get_interview_repo] = lambda: InterviewRepository(db=db)
    app.dependency_overrides[get_resume_repo] = lambda: ResumeRepository(db=db)
    app.dependency_overrides[get_job_context_repo] = lambda: JobContextRepository(db=db)
    app.dependency_overrides[get_profile_repo] = lambda: ProfileRepository(db=db)
    app.dependency_overrides[get_question_repo] = lambda: QuestionRepository(db=db)
    app.dependency_overrides[get_llm_router_factory] = lambda: lambda: FakeRouter(configured=False)
    app.dependency_overrides[get_question_llm_factory] = lambda: lambda: state["router"]
    with TestClient(app) as client:
        yield {"client": client, "db": db, "state": state, "monkeypatch": monkeypatch}
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def _user(client, email: str) -> dict[str, str]:
    res = client.post("/api/v1/auth/register", json={"email": email, "password": "Password123!"})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _job(client, headers, **extra) -> str:
    body = {"role_title": "Senior Backend Engineer", "company_name": "FreshCart", "jd_text": JD}
    res = client.post("/api/v2/job-contexts", json={**body, **extra}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["job_context_id"]


def _resume(client, headers) -> str:
    res = client.post(
        "/api/v2/resumes",
        files={"file": ("resume.pdf", make_pdf(), "application/pdf")},
        headers=headers,
    )
    assert res.status_code == 201, res.text
    return res.json()["resume_id"]


def _generate(client, headers, **body):
    return client.post("/api/v2/questions/generate", json=body, headers=headers)


# --------------------------------------------------------------------------- bank
def test_schema_v7_seeds_bank_with_original_ids(env):
    c, db = env["client"], env["db"]
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION >= 7
    h = _user(c, "bank@example.com")
    res = c.get("/api/v2/questions", headers=h)
    assert res.status_code == 200
    body = res.json()
    ids = [q["question_id"] for q in body["questions"]]
    assert ids == [q.id for q in QUESTION_REGISTRY]
    first = body["questions"][0]
    assert first["shared"] is True and first["provenance"] == "approved_bank"
    assert first["lifecycle"] == "approved" and first["rubric_ref"].endswith("-v1")
    assert first["competencies"]

    # v1 API is unchanged.
    v1 = c.get("/api/v1/questions", headers=h).json()
    assert [q["id"] for q in v1["questions"]] == [q.id for q in QUESTION_REGISTRY]

    tech = c.get("/api/v2/questions", params={"question_type": "technical"}, headers=h).json()
    assert tech["total"] and all(q["question_type"] == "technical" for q in tech["questions"])
    found = c.get("/api/v2/questions", params={"search": "conflict"}, headers=h).json()
    assert [q["question_id"] for q in found["questions"]] == ["beh-conflict-resolution"]

    # Seeding is idempotent.
    with db.connection() as conn:
        from app.questions.repository import seed_approved_bank

        seed_approved_bank(conn)
        n = conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"]
    assert n == len(QUESTION_REGISTRY)


def test_generate_without_provider_falls_back_to_bank(env):
    c, db = env["client"], env["db"]
    h = _user(c, "fb@example.com")
    jcid = _job(c, h)
    res = _generate(c, h, job_context_id=jcid, interview_type="technical", count=3)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["method"] == "fallback" and body["warnings"] == ["ai_generation_not_configured"]
    assert len(body["questions"]) == 3
    assert all(q["provenance"] == "approved_bank" for q in body["questions"])
    assert all(q["question_type"] == "technical" for q in body["questions"])
    with db.connection() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM questions WHERE owner_id IS NOT NULL")
        assert n.fetchone()["n"] == 0


def test_generate_applies_grounding_and_dedup(env):
    c = env["client"]
    h = _user(c, "gen@example.com")
    jcid = _job(c, h)
    rid = _resume(c, h)
    bank_text = QUESTION_REGISTRY[0].title
    env["state"]["router"] = FakeRouter(
        {
            "questions": [
                GOOD,
                GOOD_2,
                {"text": bank_text, "question_type": "behavioral"},
                {"text": GOOD["text"].lower(), "question_type": "technical"},
                {
                    "text": "How would you scale checkout like Zomato does for its customers?",
                    "question_type": "system_design",
                },
                {
                    "text": "You led the Kafka migration. What went wrong?",
                    "question_type": "behavioral",
                },
                {
                    "text": "As you led the team at Acme Payments, how did you mentor engineers?",
                    "question_type": "leadership",
                },
                {"text": "Why do you want this job at FreshCart?", "question_type": "hr"},
            ]
        }
    )
    res = _generate(c, h, job_context_id=jcid, resume_id=rid, interview_type="mixed", count=5)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["method"] == "ai"
    texts = [q["text"] for q in body["questions"]]
    assert texts == [
        GOOD["text"],
        GOOD_2["text"],
        "As you led the team at Acme Payments, how did you mentor engineers?",
    ]
    reasons = {r["reason"] for r in body["rejected"]}
    assert {"exact_duplicate", "ungrounded_reference", "presumed_experience"} <= reasons
    assert "type_not_requested" in reasons  # hr is not part of a mixed interview
    assert "ungrounded_skills_dropped:1" in body["warnings"]  # Rust is not in JD or resume

    q = body["questions"][0]
    assert q["provenance"] == "generated" and q["lifecycle"] == "draft" and q["shared"] is False
    assert q["skills"] == ["PostgreSQL", "REST APIs"]
    assert {"source": "job_description", "kind": "skill", "value": "PostgreSQL"} in q["grounding"]
    assert q["source_job_context_id"] == jcid and q["source_resume_id"] == rid
    assert q["generation_model"] == "fake/fake-1"

    request = env["state"]["router"].requests[0]
    assert request.purpose == "question_generation" and request.json_output
    assert "asha.verma@example.com" not in request.user and "98765" not in request.user
    assert "PostgreSQL" in request.user and "<job>" in request.user
    assert "<job>" not in request.system.split("Use only")[0]


def test_generate_provider_failure_and_all_rejected_fall_back(env):
    c = env["client"]
    h = _user(c, "fail@example.com")
    env["state"]["router"] = FakeRouter(error=LLMExhaustedError(attempts=[]))
    res = _generate(c, h, role_title="Data Engineer", interview_type="behavioral", count=2)
    assert res.json()["method"] == "fallback"
    assert res.json()["warnings"] == ["ai_generation_failed"]

    env["state"]["router"] = FakeRouter(
        {"questions": [{"text": "You built Netflix. Explain.", "question_type": "behavioral"}]}
    )
    res = _generate(c, h, role_title="Data Engineer", interview_type="behavioral", count=2)
    body = res.json()
    assert body["method"] == "fallback" and "no_grounded_questions" in body["warnings"]
    assert body["rejected"][0]["reason"] in {"ungrounded_reference", "presumed_experience"}


def test_generate_validation_and_scoping(env):
    c = env["client"]
    a, b = _user(c, "a5@example.com"), _user(c, "b5@example.com")
    assert _generate(c, a).status_code == 400
    assert _generate(c, a).json()["detail"]["code"] == "role_required"
    jcid = _job(c, a)
    other = _generate(c, b, job_context_id=jcid)
    assert other.status_code == 404 and other.json()["detail"]["code"] == "job_context_not_found"
    assert _generate(c, a, role_title="Dev", count=11).status_code == 422
    assert _generate(c, a, role_title="Dev", resume_id="res_missing").status_code == 404


def test_generation_rate_limit(env):
    c = env["client"]
    env["monkeypatch"].setenv("QUESTION_GENERATIONS_PER_HOUR", "2")
    h = _user(c, "rl5@example.com")
    for _ in range(2):
        assert _generate(c, h, role_title="Dev").status_code == 200
    res = _generate(c, h, role_title="Dev")
    assert res.status_code == 429 and res.headers.get("Retry-After")


# --------------------------------------------------------------------------- lifecycle
def test_lifecycle_and_owner_isolation(env):
    c = env["client"]
    a, b = _user(c, "own@example.com"), _user(c, "oth@example.com")
    jcid = _job(c, a)
    env["state"]["router"] = FakeRouter({"questions": [GOOD]})
    qid = _generate(c, a, job_context_id=jcid, interview_type="technical", count=1).json()[
        "questions"
    ][0]["question_id"]

    assert c.get(f"/api/v2/questions/{qid}", headers=b).status_code == 404
    assert all(
        q["question_id"] != qid for q in c.get("/api/v2/questions", headers=b).json()["questions"]
    )
    blocked = c.patch(f"/api/v2/questions/{qid}", json={"lifecycle": "approved"}, headers=b)
    assert blocked.status_code == 404
    shared = c.patch(
        "/api/v2/questions/beh-intro-background", json={"lifecycle": "retired"}, headers=a
    )
    assert shared.status_code == 403

    ok = c.patch(f"/api/v2/questions/{qid}", json={"lifecycle": "approved"}, headers=a)
    assert ok.status_code == 200 and ok.json()["lifecycle"] == "approved"
    mine = c.get("/api/v2/questions", params={"mine_only": True}, headers=a).json()
    assert [q["question_id"] for q in mine["questions"]] == [qid]

    c.patch(f"/api/v2/questions/{qid}", json={"lifecycle": "retired"}, headers=a)
    assert c.get("/api/v2/questions", params={"mine_only": True}, headers=a).json()["total"] == 0
    retired = c.get("/api/v2/questions", params={"lifecycle": "retired"}, headers=a).json()
    assert retired["total"] == 1

    # Deleting the job context keeps the question but unlinks it.
    assert c.delete(f"/api/v2/job-contexts/{jcid}", headers=a).status_code == 204
    assert c.get(f"/api/v2/questions/{qid}", headers=a).json()["source_job_context_id"] is None


def test_user_entered_question(env):
    c = env["client"]
    h = _user(c, "ue@example.com")
    res = c.post(
        "/api/v2/questions",
        json={
            "text": "Walk me through how you debug a slow SQL query.",
            "question_type": "technical",
            "skills": ["postgres"],
        },
        headers=h,
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["provenance"] == "user_entered" and body["lifecycle"] == "approved"
    assert body["skills"] == ["PostgreSQL"] and body["target_duration_seconds"] == 150


# --------------------------------------------------------------------------- interviews
def test_interview_uses_approved_tailored_questions_first(env):
    c = env["client"]
    h = _user(c, "iv5@example.com")
    jcid = _job(c, h)
    env["state"]["router"] = FakeRouter({"questions": [GOOD, GOOD_2]})
    generated = _generate(c, h, job_context_id=jcid, interview_type="mixed", count=2).json()
    first, second = (q["question_id"] for q in generated["questions"])
    c.patch(f"/api/v2/questions/{second}", json={"lifecycle": "approved"}, headers=h)

    res = c.post(
        "/api/v2/interviews",
        json={"job_context_id": jcid, "interview_type": "mixed", "question_count": 3},
        headers=h,
    )
    assert res.status_code == 201, res.text
    iid = res.json()["interview_id"]
    started = c.post(f"/api/v2/interviews/{iid}/start", json={}, headers=h).json()
    turn = started["current_turn"]
    assert turn["question_id"] == second and turn["provenance"] == "generated"
    assert first != second  # the draft one is not used until approved


def test_interview_with_explicit_question_ids(env):
    c = env["client"]
    a, b = _user(c, "ex5@example.com"), _user(c, "ex6@example.com")
    mine = c.post(
        "/api/v2/questions",
        json={"text": "Explain how you would shard a users table.", "question_type": "technical"},
        headers=a,
    ).json()["question_id"]
    body = {"role_title": "Backend Engineer", "question_ids": [mine, "tech-db-indexing-strategies"]}
    res = c.post("/api/v2/interviews", json=body, headers=a)
    assert res.status_code == 201, res.text
    assert res.json()["planned_question_count"] == 2
    started = c.post(
        f"/api/v2/interviews/{res.json()['interview_id']}/start", json={}, headers=a
    ).json()
    assert started["current_turn"]["question_id"] == mine
    assert started["current_turn"]["provenance"] == "user_entered"

    other = c.post("/api/v2/interviews", json=body, headers=b)
    assert other.status_code == 404 and other.json()["detail"]["code"] == "question_not_found"
    c.patch(f"/api/v2/questions/{mine}", json={"lifecycle": "retired"}, headers=a)
    assert c.post("/api/v2/interviews", json=body, headers=a).status_code == 404


# --------------------------------------------------------------------------- units
def test_duplicate_detection():
    existing = [("q1", "Tell me about a time you handled conflict with a teammate.")]
    assert duplicate_of("tell me about a time you handled CONFLICT with a teammate", existing) == (
        "exact_duplicate",
        "q1",
    )
    near = "Tell me about a time you handled a conflict with your teammate."
    assert duplicate_of(near, existing) == ("near_duplicate", "q1")
    assert duplicate_of("How would you design a rate limiter?", existing) is None


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Tell me about a time you led a migration to PostgreSQL.", None),
        ("Have you built REST APIs with Python?", None),
        ("You led the Kafka rollout; what would you change?", "presumed_experience"),
        ("Your work at Google on search: what did you learn?", "ungrounded_reference"),
        ("You reduced latency by 70%. How?", "presumed_experience"),
        ("You reduced latency by 40%. How?", None),
        ("How would you handle orders for Swiggy?", "ungrounded_reference"),
    ],
)
def test_check_draft_guards(text, reason):
    ctx = GenerationContext(
        role_title="Backend Engineer",
        jd_text="Build REST APIs in Python and PostgreSQL. Kafka is a plus.",
        resume_text="Led migration to PostgreSQL, cutting latency by 40%.",
        resume_skills=["Python", "PostgreSQL"],
    )
    draft = DraftQuestion(text=text, question_type="technical")
    values, got, _ = check_draft(draft, ctx, ("technical",), None)
    assert got == reason
    assert (values is None) == (reason is not None)
