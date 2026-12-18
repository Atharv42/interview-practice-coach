"""WP4: job context, resume upload/extraction/corrections, candidate profile, interview links."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_user_repo
from app.api.interviews import get_interview_repo
from app.api.job_contexts import get_job_context_repo
from app.api.profile import get_profile_repo
from app.api.resumes import get_llm_router_factory, get_resume_repo
from app.interview.repository import InterviewRepository
from app.jobctx.parser import parse_job_description
from app.jobctx.repository import JobContextRepository
from app.llm.base import LLMExhaustedError
from app.main import app
from app.privacy import redact_pii
from app.profile.repository import ProfileRepository
from app.resume.repository import ResumeRepository
from app.skills import find_skills
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.user_repository import UserRepository
from tests.resume_fixtures import (
    PNG_BYTES,
    RESUME_TEXT,
    make_blank_pdf,
    make_docx,
    make_encrypted_pdf,
    make_pdf,
    make_zip_not_docx,
)

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

JD = """Senior Backend Engineer

About us
We run the largest grocery delivery network in Gujarat.

Responsibilities
- Design and build REST APIs for order management
- Own reliability of payment services

Requirements
- 5+ years of backend development with Python or Go
- Strong PostgreSQL and Docker experience

Nice to have
- Kubernetes and Kafka
- Experience with AWS
"""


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
        return schema.model_validate(self.data), None


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "wp4.db"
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
    app.dependency_overrides[get_llm_router_factory] = lambda: lambda: state["router"]
    with TestClient(app) as client:
        yield {"client": client, "db": db, "state": state, "monkeypatch": monkeypatch}
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def _user(client, email: str) -> dict[str, str]:
    res = client.post("/api/v1/auth/register", json={"email": email, "password": "Password123!"})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _upload(client, headers, data=None, name="resume.pdf", mime=PDF_MIME, **params):
    return client.post(
        "/api/v2/resumes",
        files={"file": (name, make_pdf() if data is None else data, mime)},
        params=params,
        headers=headers,
    )


def _count(db, table: str) -> int:
    with db.connection() as conn:
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


# --------------------------------------------------------------------------- schema
def test_schema_v6_tables_and_interview_columns(env):
    db = env["db"]
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION >= 6
    for table in ("job_contexts", "resumes", "resume_fields", "candidate_profiles"):
        assert _count(db, table) == 0
    with db.connection() as conn:
        assert db._has_column(conn, "interviews", "job_context_id")
        assert db._has_column(conn, "interviews", "resume_id")


# --------------------------------------------------------------------------- resume upload
def test_pdf_upload_extracts_fields_with_provenance(env):
    c = env["client"]
    h = _user(c, "pdf@example.com")
    res = _upload(c, h)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["file_type"] == "pdf" and body["page_count"] == 1
    assert body["parse_method"] == "deterministic" and body["extracted_text"] is None
    assert {"Python", "FastAPI", "PostgreSQL", "Docker", "AWS"} <= set(body["skills"])
    assert all(f["provenance"] == "extracted" for s in body["sections"].values() for f in s)
    experience = body["sections"]["experience"]
    assert experience[0]["value"]["start"] == "Jan 2021" and experience[0]["value"]["end"]
    assert "Acme Payments" in experience[0]["value"]["heading"]
    assert body["years_experience"] >= 8
    assert body["sections"]["education"][0]["value"]["year"] == "2017"
    assert body["sections"]["certifications"][0]["value"]["text"].startswith("AWS Certified")

    with_text = c.get(f"/api/v2/resumes/{body['resume_id']}?include_text=true", headers=h)
    assert "Acme Payments" in with_text.json()["extracted_text"]
    listing = c.get("/api/v2/resumes", headers=h).json()
    assert listing["total"] == 1 and "extracted_text" not in listing["resumes"][0]


def test_docx_and_txt_uploads(env):
    c = env["client"]
    h = _user(c, "docx@example.com")
    docx = _upload(c, h, make_docx(), "cv.docx", DOCX_MIME)
    assert docx.status_code == 201, docx.text
    assert docx.json()["file_type"] == "docx" and "Kubernetes" in docx.json()["skills"]
    txt = _upload(c, h, RESUME_TEXT.encode() + b"\nExtra line", "cv.txt", "text/plain")
    assert txt.status_code == 201 and txt.json()["file_type"] == "txt"


def test_same_file_is_reused_not_duplicated(env):
    c, db = env["client"], env["db"]
    h = _user(c, "reuse@example.com")
    first = _upload(c, h)
    second = _upload(c, h, name="renamed.pdf")
    assert first.status_code == 201 and second.status_code == 200
    assert second.json()["reused"] is True
    assert second.json()["resume_id"] == first.json()["resume_id"]
    assert _count(db, "resumes") == 1


@pytest.mark.parametrize(
    ("data", "name", "mime", "status", "code"),
    [
        (PNG_BYTES, "resume.pdf", PDF_MIME, 415, "content_mismatch"),
        (make_pdf(), "resume.pdf", "image/png", 415, "mime_mismatch"),
        (make_zip_not_docx(), "resume.docx", DOCX_MIME, 415, "content_mismatch"),
        (b"%PDF-1.4\n garbage that is not a pdf", "resume.pdf", PDF_MIME, 400, "corrupted_file"),
        (make_encrypted_pdf(), "resume.pdf", PDF_MIME, 400, "encrypted_pdf"),
        (make_blank_pdf(), "scan.pdf", PDF_MIME, 422, "no_text_extracted"),
        (
            b"MZ\x90\x00binary",
            "resume.exe",
            "application/octet-stream",
            415,
            "unsupported_file_type",
        ),
        (make_pdf(), "resume.txt", "text/plain", 415, "content_mismatch"),
        (b"", "resume.pdf", PDF_MIME, 400, "empty_file"),
    ],
)
def test_rejected_files_are_not_stored(env, data, name, mime, status, code):
    c, db = env["client"], env["db"]
    h = _user(c, "bad@example.com")
    res = _upload(c, h, data, name, mime)
    assert res.status_code == status, res.text
    assert res.json()["detail"]["code"] == code
    assert _count(db, "resumes") == 0


def test_size_and_page_caps(env):
    c, mp = env["client"], env["monkeypatch"]
    h = _user(c, "caps@example.com")
    mp.setenv("RESUME_MAX_UPLOAD_MB", "1")
    big = make_pdf() + b"%" + b"x" * (1024 * 1024)
    too_big = _upload(c, h, big)
    assert too_big.status_code == 413 and too_big.json()["detail"]["code"] == "file_too_large"

    mp.setenv("RESUME_MAX_PAGES", "1")
    capped = _upload(c, h, make_pdf(pages=3))
    assert capped.status_code == 201
    assert capped.json()["page_count"] == 3 and "pages_truncated" in capped.json()["warnings"]


def test_upload_rate_limit(env):
    c, mp = env["client"], env["monkeypatch"]
    mp.setenv("RESUME_UPLOADS_PER_HOUR", "2")
    h = _user(c, "rate@example.com")
    assert _upload(c, h).status_code == 201
    assert _upload(c, h).status_code == 200
    third = _upload(c, h)
    assert third.status_code == 429 and third.headers.get("Retry-After")


# --------------------------------------------------------------------------- corrections
def test_corrections_survive_reextraction(env):
    c = env["client"]
    h = _user(c, "fix@example.com")
    rid = _upload(c, h).json()["resume_id"]
    url = f"/api/v2/resumes/{rid}/fields"
    res = c.patch(
        url,
        json={
            "corrections": [
                {"section": "skills", "action": "set", "value": {"name": "graphql"}},
                {"section": "skills", "key": "python", "action": "verify"},
                {"section": "skills", "key": "aws", "action": "remove"},
                {
                    "section": "experience",
                    "key": "exp-1",
                    "action": "set",
                    "value": {"heading": "Staff Engineer, Acme Payments", "start": "2021"},
                },
            ]
        },
        headers=h,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    skills = {f["key"]: f for f in body["sections"]["skills"]}
    assert skills["graphql"]["provenance"] == "user_entered"
    assert skills["graphql"]["value"]["name"] == "GraphQL"
    assert skills["python"]["provenance"] == "user_verified"
    assert "aws" not in skills and body["removed_count"] == 1
    exp1 = body["sections"]["experience"][0]
    assert exp1["provenance"] == "user_entered" and exp1["value"]["heading"].startswith("Staff")

    again = c.post(f"/api/v2/resumes/{rid}/reparse", headers=h).json()
    skills = {f["key"]: f for f in again["sections"]["skills"]}
    assert "aws" not in skills  # a removed value is never re-extracted
    assert skills["python"]["provenance"] == "user_verified"
    assert skills["graphql"]["provenance"] == "user_entered"
    exp = {f["key"]: f for f in again["sections"]["experience"]}
    assert exp["exp-1"]["value"]["heading"].startswith("Staff")
    assert exp["exp-2"]["provenance"] == "extracted"
    assert again["skipped_user_fields"] >= 3


def test_correction_validation(env):
    c = env["client"]
    h = _user(c, "val@example.com")
    rid = _upload(c, h).json()["resume_id"]
    url = f"/api/v2/resumes/{rid}/fields"
    missing = c.patch(
        url,
        json={"corrections": [{"section": "skills", "key": "nope", "action": "verify"}]},
        headers=h,
    )
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "field_not_found"
    bad_years = c.patch(
        url,
        json={
            "corrections": [
                {
                    "section": "summary",
                    "key": "years_experience",
                    "action": "set",
                    "value": {"years": 99},
                }
            ]
        },
        headers=h,
    )
    assert bad_years.status_code == 400 and bad_years.json()["detail"]["code"] == "invalid_value"
    bad_section = c.patch(
        url, json={"corrections": [{"section": "hobbies", "action": "remove"}]}, headers=h
    )
    assert bad_section.status_code == 422


# --------------------------------------------------------------------------- optional AI pass
def test_ai_structuring_is_grounded_and_redacted(env):
    c, state = env["client"], env["state"]
    state["router"] = FakeRouter(
        data={
            "skills": ["Python", "Rust", "FastAPI"],
            "experience": [
                {
                    "title": "Senior Software Engineer",
                    "company": "Acme Payments",
                    "start": "Jan 2021",
                    "end": "Present",
                    "highlights": [
                        "Mentored four engineers and ran design reviews",
                        "Invented the internet",
                    ],
                },
                {"title": "CTO", "company": "Imaginary Corp"},
            ],
            "education": [
                {
                    "degree": "B.Tech in Computer Science",
                    "institution": "Gujarat Technological University",
                    "year": "2017",
                }
            ],
            "certifications": ["AWS Certified Solutions Architect - Associate", "PMP"],
        }
    )
    h = _user(c, "ai@example.com")
    body = _upload(c, h, use_ai="true").json()
    assert body["parse_method"] == "deterministic+ai"
    assert "Rust" not in body["skills"]  # not in the resume, so dropped
    assert any(w.startswith("ai_values_dropped_not_in_resume") for w in body["warnings"])
    experience = body["sections"]["experience"]
    assert len(experience) == 1 and experience[0]["provenance"] == "llm_extracted"
    assert experience[0]["value"]["highlights"] == [
        "Mentored four engineers and ran design reviews"
    ]
    certs = [f["value"]["text"] for f in body["sections"]["certifications"]]
    assert certs == ["AWS Certified Solutions Architect - Associate"]

    prompt = state["router"].requests[0].user
    assert "asha.verma@example.com" not in prompt and "98765 43210" not in prompt
    assert "[email]" in prompt and "<resume>" in prompt


def test_ai_unavailable_falls_back_to_deterministic(env):
    c, state = env["client"], env["state"]
    h = _user(c, "noai@example.com")
    not_configured = _upload(c, h, use_ai="true").json()
    assert not_configured["parse_method"] == "deterministic"
    assert "ai_structuring_not_configured" in not_configured["warnings"]

    state["router"] = FakeRouter(error=LLMExhaustedError(attempts=[]))
    rid = not_configured["resume_id"]
    failed = c.post(f"/api/v2/resumes/{rid}/reparse?use_ai=true", headers=h).json()
    assert failed["parse_method"] == "deterministic"
    assert "ai_structuring_failed" in failed["warnings"]
    assert "Python" in failed["skills"]


# --------------------------------------------------------------------------- job context
def test_job_context_parses_jd_without_inventing_company_facts(env):
    c = env["client"]
    h = _user(c, "jd@example.com")
    res = c.post(
        "/api/v2/job-contexts",
        json={
            "role_title": "Senior Backend Engineer",
            "company_name": "FreshCart",
            "jd_text": JD,
            "company_notes": "Series B, 300 employees",
        },
        headers=h,
    )
    assert res.status_code == 201, res.text
    parsed = res.json()["parsed"]
    assert parsed["responsibilities"][0].startswith("Design and build REST APIs")
    assert {"Python", "PostgreSQL", "Docker"} <= set(parsed["required_skills"])
    assert "Go" not in parsed["required_skills"]  # bare "Go" is too ambiguous to match
    assert {"Kubernetes", "Kafka", "AWS"} <= set(parsed["preferred_skills"])
    assert "REST APIs" in parsed["mentioned_skills"]
    assert parsed["years_required"] == 5
    assert res.json()["effective_seniority"] == "senior"
    facts = parsed["company_facts"]
    assert {f["source"] for f in facts} == {"job_description", "user_notes"}
    assert all(f["verified"] is False for f in facts)

    jcid = res.json()["job_context_id"]
    patched = c.patch(
        f"/api/v2/job-contexts/{jcid}",
        json={"jd_text": "Requirements\n- Java and Spring Boot"},
        headers=h,
    ).json()
    assert patched["parsed"]["required_skills"] == ["Java", "Spring Boot"]
    assert patched["company_name"] == "FreshCart"


def test_job_context_role_only_and_validation(env):
    c, mp = env["client"], env["monkeypatch"]
    h = _user(c, "role@example.com")
    role_only = c.post("/api/v2/job-contexts", json={"role_title": "Data Analyst"}, headers=h)
    assert role_only.status_code == 201
    assert role_only.json()["parsed"]["responsibilities"] == []
    blank = c.post("/api/v2/job-contexts", json={"role_title": "   "}, headers=h)
    assert blank.status_code == 422
    assert c.post("/api/v2/job-contexts", json={}, headers=h).status_code == 422
    mp.setenv("JD_MAX_CHARS", "1000")
    long_jd = c.post(
        "/api/v2/job-contexts", json={"role_title": "Analyst", "jd_text": "x" * 1001}, headers=h
    )
    assert long_jd.status_code == 422 and long_jd.json()["detail"]["code"] == "jd_too_long"


# --------------------------------------------------------------------------- interview links
def test_interview_uses_job_context_and_resume(env):
    c = env["client"]
    h = _user(c, "link@example.com")
    jc = c.post(
        "/api/v2/job-contexts",
        json={"role_title": "Senior Backend Engineer", "jd_text": JD},
        headers=h,
    ).json()
    rid = _upload(c, h).json()["resume_id"]
    res = c.post(
        "/api/v2/interviews",
        json={"job_context_id": jc["job_context_id"], "resume_id": rid, "question_count": 2},
        headers=h,
    )
    assert res.status_code == 201, res.text
    interview = res.json()
    assert interview["role_title"] == "Senior Backend Engineer"
    assert interview["difficulty"] == "senior"
    assert interview["job_context_id"] == jc["job_context_id"] and interview["resume_id"] == rid

    assert c.delete(f"/api/v2/resumes/{rid}", headers=h).status_code == 204
    assert c.delete(f"/api/v2/job-contexts/{jc['job_context_id']}", headers=h).status_code == 204
    after = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    assert after["resume_id"] is None and after["job_context_id"] is None
    assert _count(env["db"], "resume_fields") == 0


def test_owner_isolation_for_resumes_job_contexts_and_profile(env):
    c = env["client"]
    alice = _user(c, "alice@example.com")
    bob = _user(c, "bob@example.com")
    rid = _upload(c, alice).json()["resume_id"]
    jcid = c.post("/api/v2/job-contexts", json={"role_title": "PM"}, headers=alice).json()[
        "job_context_id"
    ]

    assert c.get(f"/api/v2/resumes/{rid}", headers=bob).status_code == 404
    assert c.post(f"/api/v2/resumes/{rid}/reparse", headers=bob).status_code == 404
    fix = {"corrections": [{"section": "skills", "key": "python", "action": "remove"}]}
    assert c.patch(f"/api/v2/resumes/{rid}/fields", json=fix, headers=bob).status_code == 404
    assert c.delete(f"/api/v2/resumes/{rid}", headers=bob).status_code == 404
    assert c.get("/api/v2/resumes", headers=bob).json()["total"] == 0
    assert c.get(f"/api/v2/job-contexts/{jcid}", headers=bob).status_code == 404
    assert c.delete(f"/api/v2/job-contexts/{jcid}", headers=bob).status_code == 404
    assert c.get("/api/v2/job-contexts", headers=bob).json()["total"] == 0

    steal = c.post("/api/v2/interviews", json={"role_title": "PM", "resume_id": rid}, headers=bob)
    assert steal.status_code == 404
    steal_jc = c.post("/api/v2/interviews", json={"job_context_id": jcid}, headers=bob)
    assert steal_jc.status_code == 404
    profile = c.patch("/api/v2/profile", json={"default_resume_id": rid}, headers=bob)
    assert profile.status_code == 404

    # The same file uploaded by Bob is a separate resume, not Alice's reused one.
    mine = _upload(c, bob)
    assert mine.status_code == 201 and mine.json()["resume_id"] != rid
    assert c.get("/api/v2/resumes").status_code == 401


# --------------------------------------------------------------------------- profile
def test_profile_crud_and_skill_sources(env):
    c = env["client"]
    h = _user(c, "profile@example.com")
    empty = c.get("/api/v2/profile", headers=h).json()
    assert empty["skills"] == [] and empty["display_name"] is None

    rid = _upload(c, h).json()["resume_id"]
    c.patch(
        f"/api/v2/resumes/{rid}/fields",
        json={"corrections": [{"section": "skills", "key": "aws", "action": "remove"}]},
        headers=h,
    )
    updated = c.patch(
        "/api/v2/profile",
        json={
            "display_name": " Asha ",
            "target_role": "Backend Engineer",
            "years_experience": 8,
            "skills": ["python", "Python", "Leadership", "graphql"],
            "default_resume_id": rid,
        },
        headers=h,
    ).json()
    assert updated["display_name"] == "Asha"
    assert updated["skills"] == ["Python", "Leadership", "GraphQL"]
    sources = {s["name"]: s for s in updated["skill_sources"]}
    assert sources["Python"]["declared"] and sources["Python"]["from_resume"]
    assert sources["GraphQL"]["declared"] and not sources["GraphQL"]["from_resume"]
    assert sources["FastAPI"]["from_resume"] and not sources["FastAPI"]["declared"]
    assert sources["FastAPI"]["resume_provenance"] == "extracted"
    assert "AWS" not in sources  # removed by the candidate

    partial = c.patch("/api/v2/profile", json={"target_role": "Staff Engineer"}, headers=h).json()
    assert partial["display_name"] == "Asha" and partial["default_resume_id"] == rid
    c.delete(f"/api/v2/resumes/{rid}", headers=h)
    assert c.get("/api/v2/profile", headers=h).json()["default_resume_id"] is None


# --------------------------------------------------------------------------- units
def test_jd_parser_without_headings_and_seniority():
    parsed = parse_job_description("- Build dashboards in Excel\n- Work with SQL", "Junior Analyst")
    assert parsed["responsibilities"] == ["Build dashboards in Excel", "Work with SQL"]
    assert parsed["seniority_hint"] == "junior"
    assert "SQL" in parsed["mentioned_skills"]


def test_skill_matching_and_pii_redaction():
    assert find_skills("CI/CD with GitHub Actions; C++ and C#; golang") == [
        "CI/CD",
        "GitHub Actions",
        "C++",
        "C#",
        "Go",
    ]
    assert find_skills("I excel at going to the rest of the meetings") == []
    redacted = redact_pii("a.b@x.io +1 (415) 555-0100 worked 2019 - 2023")
    assert "[email]" in redacted and "[phone]" in redacted and "2019 - 2023" in redacted


def test_migration_script_copies_wp4_tables(tmp_path):
    from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_target

    src = Database(db_path=str(tmp_path / "src.db"))
    jcid = JobContextRepository(src).create("usr_x", {"role_title": "QA"}, {})
    ProfileRepository(src).update("usr_x", {"target_role": "QA", "default_job_context_id": jcid})
    src.close()
    target = Database(db_path=str(tmp_path / "dst.db"))
    try:
        counts = migrate_sqlite_to_target(str(tmp_path / "src.db"), target)
        assert counts["job_contexts"] == 1 and counts["candidate_profiles"] == 1
        assert ProfileRepository(target).get_or_create("usr_x")["default_job_context_id"] == jcid
    finally:
        target.close()
