"""Provider-neutral LLM request/response types, errors, and the provider protocol."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

CAPABILITY_TEXT = "text"
CAPABILITY_JSON = "json"


@dataclass(frozen=True)
class LLMRequest:
    """One completion request. Candidate text belongs in ``user``, never in ``system``."""

    system: str
    user: str
    purpose: str = "general"
    json_output: bool = False
    max_output_tokens: int | None = None
    owner_id: str | None = None

    def required_capabilities(self) -> frozenset[str]:
        return frozenset({CAPABILITY_JSON} if self.json_output else {CAPABILITY_TEXT})


@dataclass(frozen=True)
class LLMResponse:
    """Completion text plus usage metadata (no prompt content is retained)."""

    text: str
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int = 0


class LLMError(Exception):
    """Base class for LLM layer errors."""

    def __init__(self, message: str, *, provider: str | None = None) -> None:
        super().__init__(message)
        self.provider = provider


class LLMTransientError(LLMError):
    """Retryable failure: HTTP 429/5xx, timeout, or network error."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, provider=provider)
        self.status_code = status_code
        self.retry_after = retry_after


class LLMPermanentError(LLMError):
    """Non-retryable failure on this provider (auth, bad request, safety block, bad shape)."""

    def __init__(
        self, message: str, *, provider: str | None = None, status_code: int | None = None
    ) -> None:
        super().__init__(message, provider=provider)
        self.status_code = status_code


class LLMOutputValidationError(LLMError):
    """Provider answered, but the output did not match the requested schema."""


class LLMRequestTooLargeError(LLMError):
    """Prompt exceeds the configured size cap; never sent to any provider."""


class LLMNotConfiguredError(LLMError):
    """No provider is configured (no API keys) or none supports the request."""


@dataclass
class ProviderAttempt:
    """Outcome of one call to one provider, kept for diagnostics (no prompt content)."""

    provider: str
    model: str
    outcome: str
    error_type: str | None = None
    status_code: int | None = None


class LLMExhaustedError(LLMError):
    """Every configured provider failed. Callers must surface this, never fabricate output."""

    def __init__(self, attempts: list[ProviderAttempt] | None = None) -> None:
        self.attempts = list(attempts or [])
        summary = ", ".join(f"{a.provider}:{a.outcome}" for a in self.attempts) or "none"
        super().__init__(f"All LLM providers failed ({summary}).")


@runtime_checkable
class LLMProvider(Protocol):
    """A single upstream model endpoint."""

    name: str
    model: str
    capabilities: frozenset[str]

    @property
    def is_configured(self) -> bool: ...

    def generate(self, request: LLMRequest, max_output_tokens: int) -> LLMResponse: ...
