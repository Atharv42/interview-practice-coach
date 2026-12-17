"""Provider router: capability check, bounded backoff, fallback, structured-output validation.

Policy
------
* Providers are tried in configured order (primary, then fallback); unconfigured ones and
  ones lacking a required capability are skipped.
* Transient errors (429, 5xx, timeout, network) are retried on the same provider with bounded
  exponential backoff plus jitter, honouring ``Retry-After`` up to the backoff cap.
* Permanent errors (auth, bad request, safety block, malformed body) move straight to the
  next provider: retrying them would only burn quota.
* Structured output is parsed and validated with Pydantic; an invalid answer gets a bounded
  number of corrective re-asks on the same provider before falling back.
* When everything fails, :class:`LLMExhaustedError` is raised. Callers must surface the
  failure (pending/failed/provider_unavailable) and never fabricate a result.
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from collections.abc import Callable, Sequence
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from app.config import Settings, load_settings
from app.llm.base import (
    LLMError,
    LLMExhaustedError,
    LLMNotConfiguredError,
    LLMOutputValidationError,
    LLMPermanentError,
    LLMProvider,
    LLMRequest,
    LLMRequestTooLargeError,
    LLMResponse,
    LLMTransientError,
    ProviderAttempt,
)
from app.llm.providers import GeminiProvider, GroqProvider
from app.llm.usage import LLMUsageRepository

logger = logging.getLogger(__name__)

ModelT = TypeVar("ModelT", bound=BaseModel)

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def extract_json_object(text: str) -> object:
    """Parse a JSON value from model output, tolerating a single surrounding code fence."""
    candidate = text.strip()
    fenced = _FENCE_RE.match(candidate)
    if fenced:
        candidate = fenced.group(1)
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            return json.loads(candidate[start : end + 1])
        raise


class LLMRouter:
    """Routes requests across providers with retries, fallback and usage metering."""

    def __init__(
        self,
        providers: Sequence[LLMProvider],
        *,
        max_retries: int = 2,
        backoff_base_seconds: float = 0.5,
        backoff_max_seconds: float = 4.0,
        max_prompt_chars: int = 24000,
        max_output_tokens: int = 1024,
        max_response_chars: int = 60000,
        structured_reasks: int = 1,
        usage: LLMUsageRepository | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.providers = list(providers)
        self.max_retries = max(0, max_retries)
        self.backoff_base_seconds = max(0.0, backoff_base_seconds)
        self.backoff_max_seconds = max(0.0, backoff_max_seconds)
        self.max_prompt_chars = max_prompt_chars
        self.max_output_tokens = max_output_tokens
        self.max_response_chars = max_response_chars
        self.structured_reasks = max(0, structured_reasks)
        self.usage = usage
        self._sleep = sleep

    # ------------------------------------------------------------------ helpers
    @property
    def configured_providers(self) -> list[LLMProvider]:
        return [p for p in self.providers if p.is_configured]

    @property
    def is_configured(self) -> bool:
        return bool(self.configured_providers)

    def _eligible(self, request: LLMRequest) -> list[LLMProvider]:
        needed = request.required_capabilities()
        return [p for p in self.configured_providers if needed <= p.capabilities]

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        delay = min(self.backoff_max_seconds, self.backoff_base_seconds * (2**attempt))
        delay += random.uniform(0, self.backoff_base_seconds / 2) if delay else 0.0
        if retry_after is not None:
            delay = max(delay, retry_after)
        return min(delay, self.backoff_max_seconds)

    def _record(
        self,
        provider: LLMProvider,
        request: LLMRequest,
        outcome: str,
        *,
        response: LLMResponse | None = None,
        error: LLMError | None = None,
    ) -> ProviderAttempt:
        status_code = getattr(error, "status_code", None)
        attempt = ProviderAttempt(
            provider=provider.name,
            model=provider.model,
            outcome=outcome,
            error_type=type(error).__name__ if error else None,
            status_code=status_code,
        )
        if self.usage is not None:
            self.usage.record(
                provider=provider.name,
                model=provider.model,
                purpose=request.purpose,
                outcome=outcome,
                error_type=attempt.error_type,
                status_code=status_code,
                input_tokens=response.input_tokens if response else None,
                output_tokens=response.output_tokens if response else None,
                latency_ms=response.latency_ms if response else 0,
                owner_id=request.owner_id,
            )
        return attempt

    def _check_size(self, request: LLMRequest) -> None:
        size = len(request.system) + len(request.user)
        if size > self.max_prompt_chars:
            raise LLMRequestTooLargeError(
                f"Prompt is {size} characters; limit is {self.max_prompt_chars}."
            )

    def _call_with_retries(
        self, provider: LLMProvider, request: LLMRequest, attempts: list[ProviderAttempt]
    ) -> LLMResponse | None:
        """Call one provider, retrying transient failures. None means: try the next provider."""
        max_tokens = request.max_output_tokens or self.max_output_tokens
        for attempt in range(self.max_retries + 1):
            try:
                response = provider.generate(request, min(max_tokens, self.max_output_tokens))
            except LLMTransientError as exc:
                attempts.append(self._record(provider, request, "transient_error", error=exc))
                if attempt < self.max_retries:
                    self._sleep(self._backoff(attempt, exc.retry_after))
                    continue
                return None
            except LLMPermanentError as exc:
                attempts.append(self._record(provider, request, "permanent_error", error=exc))
                return None
            if len(response.text) > self.max_response_chars:
                err = LLMPermanentError("response exceeds size cap", provider=provider.name)
                attempts.append(self._record(provider, request, "oversized", error=err))
                return None
            attempts.append(self._record(provider, request, "success", response=response))
            return response
        return None  # pragma: no cover - loop always returns

    # ------------------------------------------------------------------ public API
    def generate(self, request: LLMRequest) -> LLMResponse:
        """Return free-text (or raw JSON text) from the first provider that succeeds."""
        self._check_size(request)
        providers = self._eligible(request)
        if not providers:
            raise LLMNotConfiguredError("No configured LLM provider supports this request.")
        attempts: list[ProviderAttempt] = []
        for provider in providers:
            response = self._call_with_retries(provider, request, attempts)
            if response is not None:
                return response
        raise LLMExhaustedError(attempts=attempts)

    def generate_structured(
        self, request: LLMRequest, schema: type[ModelT]
    ) -> tuple[ModelT, LLMResponse]:
        """Return a validated ``schema`` instance; re-ask on invalid output, then fall back."""
        if not request.json_output:
            request = LLMRequest(
                system=request.system,
                user=request.user,
                purpose=request.purpose,
                json_output=True,
                max_output_tokens=request.max_output_tokens,
                owner_id=request.owner_id,
            )
        self._check_size(request)
        providers = self._eligible(request)
        if not providers:
            raise LLMNotConfiguredError("No configured LLM provider supports JSON output.")

        attempts: list[ProviderAttempt] = []
        for provider in providers:
            current = request
            for _ in range(self.structured_reasks + 1):
                response = self._call_with_retries(provider, current, attempts)
                if response is None:
                    break
                try:
                    parsed = schema.model_validate(extract_json_object(response.text))
                    return parsed, response
                except (ValueError, ValidationError) as exc:
                    err = LLMOutputValidationError(
                        f"schema validation failed: {type(exc).__name__}", provider=provider.name
                    )
                    attempts.append(self._record(provider, current, "invalid_output", error=err))
                    logger.info(
                        "LLM %s returned invalid structured output; re-asking", provider.name
                    )
                    current = LLMRequest(
                        system=request.system,
                        user=(
                            request.user
                            + "\n\nYour previous reply was not valid JSON for the required "
                            "schema. Reply with only one JSON object matching this JSON Schema:\n"
                            + json.dumps(schema.model_json_schema(), separators=(",", ":"))
                        ),
                        purpose=request.purpose,
                        json_output=True,
                        max_output_tokens=request.max_output_tokens,
                        owner_id=request.owner_id,
                    )
        raise LLMExhaustedError(attempts=attempts)


def build_providers(cfg: Settings) -> list[LLMProvider]:
    """Instantiate providers in configured order (primary first, fallback second, no repeats)."""
    factories: dict[str, Callable[[], LLMProvider]] = {
        "gemini": lambda: GeminiProvider(
            api_key=cfg.gemini_api_key,
            model=cfg.gemini_model,
            base_url=cfg.gemini_base_url,
            timeout_seconds=cfg.llm_timeout_seconds,
        ),
        "groq": lambda: GroqProvider(
            api_key=cfg.groq_api_key,
            model=cfg.groq_model,
            base_url=cfg.groq_base_url,
            timeout_seconds=cfg.llm_timeout_seconds,
        ),
    }
    order: list[str] = []
    for name in (cfg.llm_primary_provider, cfg.llm_fallback_provider):
        if name in factories and name not in order:
            order.append(name)
        elif name and name not in factories and name != "none":
            logger.warning("Unknown LLM provider %r ignored (expected gemini or groq)", name)
    return [factories[name]() for name in order]


def get_llm_router(settings: Settings | None = None) -> LLMRouter:
    """Build a router from settings. Cheap: providers hold no connections between calls."""
    cfg = settings or load_settings()
    return LLMRouter(
        build_providers(cfg),
        max_retries=cfg.llm_max_retries,
        backoff_base_seconds=cfg.llm_backoff_base_seconds,
        backoff_max_seconds=cfg.llm_backoff_max_seconds,
        max_prompt_chars=cfg.llm_max_prompt_chars,
        max_output_tokens=cfg.llm_max_output_tokens,
        max_response_chars=cfg.llm_max_response_chars,
        structured_reasks=cfg.llm_structured_reasks,
        usage=LLMUsageRepository(),
    )
