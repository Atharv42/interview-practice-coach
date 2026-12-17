"""WP2 LLM provider layer: adapters, retry/backoff, fallback, structured output, metering."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api.auth import get_user_repo
from app.config import load_settings
from app.llm import (
    GeminiProvider,
    GroqProvider,
    LLMExhaustedError,
    LLMNotConfiguredError,
    LLMRequest,
    LLMRequestTooLargeError,
    LLMRouter,
    LLMUsageRepository,
    build_providers,
    extract_json_object,
)
from app.main import app
from app.pipeline import coaching_engine
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.user_repository import UserRepository

TRANSCRIPT = (
    "At my previous company we had a slow checkout service. I profiled it, added caching "
    "and cut p95 latency by 40 percent within two sprints."
)


class Verdict(BaseModel):
    score: int
    summary: str


def _gemini_ok(text: str, prompt_tokens: int = 11, out_tokens: int = 7) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": out_tokens,
            },
        },
    )


def _groq_ok(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3},
        },
    )


class Script:
    """Mock transport replaying a fixed list of responses/exceptions and recording requests."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _gemini(script: Script, key: str = "g-key") -> GeminiProvider:
    return GeminiProvider(
        api_key=key,
        model="gemini-test",
        base_url="https://gemini.test/v1beta",
        timeout_seconds=5,
        transport=script.transport,
    )


def _groq(script: Script, key: str = "q-key") -> GroqProvider:
    return GroqProvider(
        api_key=key,
        model="groq-test",
        base_url="https://groq.test/openai/v1",
        timeout_seconds=5,
        transport=script.transport,
    )


def _router(*providers, sleeps=None, usage=None, **kw) -> LLMRouter:
    recorded = sleeps if sleeps is not None else []
    return LLMRouter(
        providers,
        sleep=recorded.append,
        usage=usage,
        backoff_base_seconds=kw.pop("backoff_base_seconds", 0.5),
        backoff_max_seconds=kw.pop("backoff_max_seconds", 4.0),
        **kw,
    )


REQ = LLMRequest(system="sys", user="hello", purpose="unit")


def test_gemini_request_shape_and_usage_parsing():
    script = Script(_gemini_ok("hi there"))
    resp = _router(_gemini(script)).generate(LLMRequest(system="S", user="U", json_output=True))
    assert resp.text == "hi there" and resp.provider == "gemini" and resp.model == "gemini-test"
    assert (resp.input_tokens, resp.output_tokens) == (11, 7)
    sent = script.requests[0]
    assert sent.url.path.endswith("/models/gemini-test:generateContent")
    assert sent.headers["x-goog-api-key"] == "g-key"
    assert "key=" not in str(sent.url)  # key never in the URL (keeps it out of logs)
    body = json.loads(sent.content)
    assert body["systemInstruction"]["parts"][0]["text"] == "S"
    assert body["contents"][0]["parts"][0]["text"] == "U"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert "temperature" not in body["generationConfig"]


def test_groq_request_shape():
    script = Script(_groq_ok('{"a": 1}'))
    resp = _router(_groq(script)).generate(LLMRequest(system="S", user="U", json_output=True))
    assert resp.provider == "groq" and resp.input_tokens == 5
    sent = script.requests[0]
    assert sent.url.path.endswith("/chat/completions")
    assert sent.headers["authorization"] == "Bearer q-key"
    body = json.loads(sent.content)
    assert body["model"] == "groq-test"
    assert body["response_format"] == {"type": "json_object"}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_transient_errors_retry_with_bounded_backoff_then_succeed():
    script = Script(
        httpx.Response(503),
        httpx.ReadTimeout("slow"),
        _gemini_ok("ok"),
    )
    sleeps: list[float] = []
    resp = _router(_gemini(script), sleeps=sleeps, max_retries=2).generate(REQ)
    assert resp.text == "ok"
    assert len(script.requests) == 3
    assert len(sleeps) == 2
    assert all(0 <= s <= 4.0 for s in sleeps)


def test_retry_after_is_honoured_but_capped():
    script = Script(httpx.Response(429, headers={"Retry-After": "120"}), _gemini_ok("ok"))
    sleeps: list[float] = []
    _router(_gemini(script), sleeps=sleeps, backoff_max_seconds=3.0).generate(REQ)
    assert sleeps == [3.0]


def test_permanent_error_is_not_retried_and_falls_back():
    g = Script(httpx.Response(401, json={"error": "bad key"}))
    q = Script(_groq_ok("from groq"))
    sleeps: list[float] = []
    resp = _router(_gemini(g), _groq(q), sleeps=sleeps, max_retries=3).generate(REQ)
    assert resp.provider == "groq" and resp.text == "from groq"
    assert len(g.requests) == 1 and sleeps == []


def test_retries_exhausted_on_primary_then_fallback():
    g = Script(httpx.Response(500), httpx.Response(502), httpx.ConnectError("down"))
    q = Script(_groq_ok("fallback"))
    resp = _router(_gemini(g), _groq(q), max_retries=2).generate(REQ)
    assert resp.provider == "groq"
    assert len(g.requests) == 3


def test_all_providers_fail_raises_typed_exhausted_error():
    g = Script(httpx.Response(400))
    q = Script(httpx.Response(503), httpx.Response(503))
    with pytest.raises(LLMExhaustedError) as info:
        _router(_gemini(g), _groq(q), max_retries=1).generate(REQ)
    outcomes = [(a.provider, a.outcome, a.status_code) for a in info.value.attempts]
    assert outcomes == [
        ("gemini", "permanent_error", 400),
        ("groq", "transient_error", 503),
        ("groq", "transient_error", 503),
    ]


def test_gemini_safety_block_is_permanent():
    g = Script(httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}))
    q = Script(_groq_ok("ok"))
    assert _router(_gemini(g), _groq(q)).generate(REQ).provider == "groq"


def test_unconfigured_providers_are_skipped():
    g = Script()
    q = Script(_groq_ok("ok"))
    resp = _router(_gemini(g, key=""), _groq(q)).generate(REQ)
    assert resp.provider == "groq" and g.requests == []
    with pytest.raises(LLMNotConfiguredError):
        _router(_gemini(g, key=""), _groq(q, key="")).generate(REQ)


def test_prompt_size_cap_rejects_before_any_call():
    g = Script()
    with pytest.raises(LLMRequestTooLargeError):
        _router(_gemini(g), max_prompt_chars=1000).generate(LLMRequest(system="s", user="x" * 2000))
    assert g.requests == []


def test_oversized_response_is_rejected_and_falls_back():
    g = Script(_gemini_ok("y" * 5000))
    q = Script(_groq_ok("short"))
    resp = _router(_gemini(g), _groq(q), max_response_chars=1000).generate(REQ)
    assert resp.text == "short"


def test_output_token_cap_is_enforced():
    g = Script(_gemini_ok("ok"))
    _router(_gemini(g), max_output_tokens=256).generate(
        LLMRequest(system="s", user="u", max_output_tokens=99999)
    )
    body = json.loads(g.requests[0].content)
    assert body["generationConfig"]["maxOutputTokens"] == 256


def test_structured_output_validates_and_reasks_once():
    g = Script(
        _gemini_ok("not json at all"), _gemini_ok('```json\n{"score": 4, "summary": "s"}\n```')
    )
    parsed, resp = _router(_gemini(g), structured_reasks=1).generate_structured(REQ, Verdict)
    assert parsed == Verdict(score=4, summary="s")
    assert len(g.requests) == 2
    reask_prompt = json.loads(g.requests[1].content)["contents"][0]["parts"][0]["text"]
    assert "not valid JSON" in reask_prompt and '"score"' in reask_prompt


def test_structured_output_falls_back_after_reasks_exhausted():
    g = Script(_gemini_ok('{"score": "high"}'), _gemini_ok('{"summary": 1}'))
    q = Script(_groq_ok('{"score": 2, "summary": "fine"}'))
    parsed, resp = _router(_gemini(g), _groq(q), structured_reasks=1).generate_structured(
        REQ, Verdict
    )
    assert resp.provider == "groq" and parsed.score == 2


def test_structured_output_all_invalid_raises():
    g = Script(_gemini_ok("[]"))
    with pytest.raises(LLMExhaustedError) as info:
        _router(_gemini(g), structured_reasks=0).generate_structured(REQ, Verdict)
    assert info.value.attempts[-1].outcome == "invalid_output"


def test_extract_json_object_handles_fences_and_prose():
    assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('Sure! {"a": 2} hope that helps') == {"a": 2}
    with pytest.raises(ValueError):
        extract_json_object("no json here")


def test_usage_rows_store_metadata_only(tmp_path):
    db = Database(db_path=str(tmp_path / "usage.db"))
    usage = LLMUsageRepository(db)
    g = Script(httpx.Response(503), _gemini_ok("SECRET ANSWER", 20, 9))
    _router(_gemini(g), usage=usage, max_retries=1).generate(
        LLMRequest(system="sys", user="candidate PII here", purpose="unit", owner_id="usr_1")
    )
    with db.connection() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM llm_usage ORDER BY rowid")]
    assert [r["outcome"] for r in rows] == ["transient_error", "success"]
    assert rows[1]["input_tokens"] == 20 and rows[1]["output_tokens"] == 9
    assert rows[1]["owner_id"] == "usr_1" and rows[1]["purpose"] == "unit"
    flat = json.dumps(rows)
    assert "SECRET ANSWER" not in flat and "candidate PII" not in flat
    summary = {(s["provider"], s["outcome"]): s for s in usage.summary()}
    assert summary[("gemini", "success")]["calls"] == 1
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION == 4
    db.close()


def test_build_providers_order_and_legacy_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("AI_COACHING_API_KEY", "legacy")
    cfg = load_settings()
    providers = build_providers(cfg)
    assert [p.name for p in providers] == ["gemini", "groq"]
    assert providers[1].is_configured  # legacy AI_COACHING_API_KEY feeds the Groq adapter
    assert cfg.ai_credentials_configured

    monkeypatch.setenv("LLM_PRIMARY_PROVIDER", "groq")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "none")
    assert [p.name for p in build_providers(load_settings())] == ["groq"]


def test_gemini_key_is_not_sent_to_groq(monkeypatch):
    """Regression: GEMINI_API_KEY used to be folded into the Groq/OpenAI coaching key."""
    monkeypatch.setenv("GEMINI_API_KEY", "g-only")
    cfg = load_settings()
    assert cfg.groq_api_key == "" and cfg.ai_coaching_api_key == ""


def _fake_router(*steps_for_gemini):
    script = Script(*steps_for_gemini)
    return _router(_gemini(script), max_retries=0, structured_reasks=0), script


def test_coaching_uses_llm_enrichment_when_available(monkeypatch):
    router, script = _fake_router(
        _gemini_ok(
            json.dumps(
                {
                    "top_strengths": ["Quantified the latency result."],
                    "areas_for_improvement": ["State your specific role earlier."],
                    "sample_polished_excerpt": "Example: I led the profiling work...",
                    "overall_delivery_summary": "Clear and specific.",
                }
            )
        )
    )
    monkeypatch.setattr(coaching_engine, "get_llm_router", lambda cfg=None: router)
    res = coaching_engine.evaluate_coaching(TRANSCRIPT, "Tell me about a project.")
    assert res.evaluation_mode == "external_ai_assisted"
    assert res.top_strengths == ["Quantified the latency result."]
    prompt = json.loads(script.requests[0].content)
    user_text = prompt["contents"][0]["parts"][0]["text"]
    assert "<candidate_answer>" in user_text and TRANSCRIPT in user_text
    assert TRANSCRIPT not in prompt["systemInstruction"]["parts"][0]["text"]


def test_coaching_reports_provider_unavailable_instead_of_silent_fallback(monkeypatch):
    router, _ = _fake_router(httpx.Response(503))
    monkeypatch.setattr(coaching_engine, "get_llm_router", lambda cfg=None: router)
    res = coaching_engine.evaluate_coaching(TRANSCRIPT, "Tell me about a project.")
    assert res.evaluation_mode == "rule_based_provider_unavailable"
    assert res.top_strengths  # deterministic baseline still returned, clearly labelled


def test_coaching_without_keys_stays_rule_based():
    res = coaching_engine.evaluate_coaching(TRANSCRIPT, "Tell me about a project.")
    assert res.evaluation_mode == "rule_based_beta"
    assert res.ai_credentials_configured is False


@pytest.fixture
def admin_client(tmp_path, monkeypatch):
    db_path = tmp_path / "admin.db"
    monkeypatch.setenv("PRACTICE_COACH_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPLOAD_TEMP_DIR", str(tmp_path / "up"))
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("AUTH_SECRET", "unit-test-signing-secret")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_ACCESS", "false")
    monkeypatch.setenv("ALLOW_OPEN_REGISTRATION", "true")
    monkeypatch.setenv("ADMIN_EMAILS", "boss@example.com")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    reset_database()
    db = Database(db_path=str(db_path))
    app.dependency_overrides[get_user_repo] = lambda: UserRepository(db=db)
    with TestClient(app) as client:
        yield client, db
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def test_admin_llm_usage_endpoint(admin_client):
    client, db = admin_client
    LLMUsageRepository(db).record(
        provider="gemini", model="m", purpose="unit", outcome="success", input_tokens=3
    )

    def token(email):
        res = client.post(
            "/api/v1/auth/register", json={"email": email, "password": "Password123!"}
        )
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    assert (
        client.get("/api/v1/admin/llm-usage", headers=token("cand@example.com")).status_code == 403
    )
    res = client.get("/api/v1/admin/llm-usage", headers=token("boss@example.com"))
    assert res.status_code == 200, res.text
    data = res.json()
    gemini = next(p for p in data["providers"] if p["name"] == "gemini")
    assert gemini["configured"] is True and gemini["role"] == "primary"
    assert data["usage"][0]["calls"] == 1 and data["usage"][0]["input_tokens"] == 3
