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
    from app.rate_limit import auth_rate_limiter

    auth_rate_limiter.reset()
    yield
    auth_rate_limiter.reset()
