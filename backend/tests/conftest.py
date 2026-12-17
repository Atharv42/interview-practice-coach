"""Pytest configuration ensuring backend root is in sys.path regardless of execution directory."""

import sys
from pathlib import Path

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_auth_rate_limiter():
    """Keep the in-process auth rate limiter from leaking state between tests."""
    from app.rate_limit import (
        auth_rate_limiter,
        question_generation_limiter,
        resume_upload_limiter,
    )

    auth_rate_limiter.reset()
    resume_upload_limiter.reset()
    question_generation_limiter.reset()
    yield
    auth_rate_limiter.reset()
    resume_upload_limiter.reset()
    question_generation_limiter.reset()


_LLM_ENV_KEYS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "AI_COACHING_API_KEY",
    "OPENAI_API_KEY",
    "LLM_PRIMARY_PROVIDER",
    "LLM_FALLBACK_PROVIDER",
)


@pytest.fixture(autouse=True)
def _no_real_llm_credentials(monkeypatch):
    """Never let a developer's real provider keys reach the network during tests."""
    for key in _LLM_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _no_background_job_worker(monkeypatch):
    """Tests drive jobs explicitly; the polling worker would make timing non-deterministic."""
    monkeypatch.setenv("JOB_WORKER_ENABLED", "false")
