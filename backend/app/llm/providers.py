"""HTTP adapters for Gemini (generateContent) and Groq (OpenAI-compatible chat completions).

Adapters use ``httpx`` directly (no vendor SDKs). They translate transport and HTTP failures
into :class:`LLMTransientError` (429, 5xx, timeouts, network) or :class:`LLMPermanentError`
(everything else) so the router can decide between retry, fallback and give-up. API keys are
sent in headers only and never logged.
"""

from __future__ import annotations

import time

import httpx

from app.llm.base import (
    CAPABILITY_JSON,
    CAPABILITY_TEXT,
    LLMPermanentError,
    LLMRequest,
    LLMResponse,
    LLMTransientError,
)

TRANSIENT_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


class _HTTPProvider:
    name = "base"
    capabilities: frozenset[str] = frozenset({CAPABILITY_TEXT, CAPABILITY_JSON})

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str,
        timeout_seconds: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.model)

    def _post(self, url: str, headers: dict[str, str], body: dict) -> tuple[dict, int]:
        started = time.monotonic()
        try:
            with httpx.Client(timeout=self.timeout_seconds, transport=self._transport) as client:
                resp = client.post(url, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            raise LLMTransientError("timeout", provider=self.name) from exc
        except httpx.TransportError as exc:
            raise LLMTransientError("network error", provider=self.name) from exc
        latency_ms = int((time.monotonic() - started) * 1000)

        if resp.status_code in TRANSIENT_STATUS or resp.status_code >= 500:
            raise LLMTransientError(
                f"HTTP {resp.status_code}",
                provider=self.name,
                status_code=resp.status_code,
                retry_after=_retry_after_seconds(resp),
            )
        if resp.status_code >= 400:
            raise LLMPermanentError(
                f"HTTP {resp.status_code}", provider=self.name, status_code=resp.status_code
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMPermanentError("non-JSON response body", provider=self.name) from exc
        if not isinstance(data, dict):
            raise LLMPermanentError("unexpected response shape", provider=self.name)
        return data, latency_ms


class GeminiProvider(_HTTPProvider):
    """Google Gemini API ``models/{model}:generateContent``."""

    name = "gemini"

    def generate(self, request: LLMRequest, max_output_tokens: int) -> LLMResponse:
        generation_config: dict[str, object] = {"maxOutputTokens": max_output_tokens}
        if request.json_output:
            generation_config["responseMimeType"] = "application/json"
        body = {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": [{"role": "user", "parts": [{"text": request.user}]}],
            "generationConfig": generation_config,
        }
        url = f"{self.base_url}/models/{self.model}:generateContent"
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}
        data, latency_ms = self._post(url, headers, body)

        candidates = data.get("candidates") or []
        if not candidates:
            reason = (data.get("promptFeedback") or {}).get("blockReason") or "no candidates"
            raise LLMPermanentError(f"empty response ({reason})", provider=self.name)
        first = candidates[0] or {}
        parts = (first.get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        if not text.strip():
            reason = first.get("finishReason") or "empty text"
            raise LLMPermanentError(f"empty response ({reason})", provider=self.name)

        usage = data.get("usageMetadata") or {}
        return LLMResponse(
            text=text,
            provider=self.name,
            model=self.model,
            input_tokens=usage.get("promptTokenCount"),
            output_tokens=usage.get("candidatesTokenCount"),
            latency_ms=latency_ms,
        )


class GroqProvider(_HTTPProvider):
    """Groq (or any OpenAI-compatible) ``/chat/completions`` endpoint."""

    name = "groq"

    def generate(self, request: LLMRequest, max_output_tokens: int) -> LLMResponse:
        body: dict[str, object] = {
            "model": self.model,
            "temperature": 0.2,
            "max_tokens": max_output_tokens,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
        }
        if request.json_output:
            body["response_format"] = {"type": "json_object"}
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        data, latency_ms = self._post(url, headers, body)

        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMPermanentError("unexpected response shape", provider=self.name) from exc
        if not str(text).strip():
            raise LLMPermanentError("empty response", provider=self.name)

        usage = data.get("usage") or {}
        return LLMResponse(
            text=str(text),
            provider=self.name,
            model=self.model,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            latency_ms=latency_ms,
        )
