"""LLM provider layer: Gemini primary, Groq fallback, structured output, usage metering."""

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
from app.llm.router import LLMRouter, build_providers, extract_json_object, get_llm_router
from app.llm.usage import LLMUsageRepository

__all__ = [
    "GeminiProvider",
    "GroqProvider",
    "LLMError",
    "LLMExhaustedError",
    "LLMNotConfiguredError",
    "LLMOutputValidationError",
    "LLMPermanentError",
    "LLMProvider",
    "LLMRequest",
    "LLMRequestTooLargeError",
    "LLMResponse",
    "LLMRouter",
    "LLMTransientError",
    "LLMUsageRepository",
    "ProviderAttempt",
    "build_providers",
    "extract_json_object",
    "get_llm_router",
]
