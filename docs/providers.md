# LLM Providers

The backend calls large language models only through `backend/app/llm/`. No other module talks to a provider directly.

| Order | Provider | Adapter | Endpoint | Default model (`*_MODEL`) |
|---|---|---|---|---|
| Primary | Google Gemini API | `GeminiProvider` | `POST {GEMINI_BASE_URL}/models/{model}:generateContent` | `gemini-3.6-flash` |
| Fallback | Groq (OpenAI-compatible) | `GroqProvider` | `POST {GROQ_BASE_URL}/chat/completions` | `llama-3.3-70b-versatile` |

Both adapters use `httpx`, so there are no vendor SDK dependencies. API keys travel in request headers only (`x-goog-api-key` for Gemini, `Authorization: Bearer` for Groq). They never appear in a URL and are never logged.

> **Model IDs are configuration, not code.** Providers retire models on short notice. Check the defaults against the live lists before each deploy: [Gemini models](https://ai.google.dev/gemini-api/docs/models) and [Groq models](https://console.groq.com/docs/models). The defaults above were taken from those pages in December 2026. Gemini 3.x models ignore `temperature`, so the Gemini adapter does not send it.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PRIMARY_PROVIDER` | `gemini` | First provider tried (`gemini` or `groq`) |
| `LLM_FALLBACK_PROVIDER` | `groq` | Second provider. Set `none` to disable fallback |
| `GEMINI_API_KEY` / `GEMINI_MODEL` / `GEMINI_BASE_URL` | – / `gemini-3.6-flash` / `https://generativelanguage.googleapis.com/v1beta` | Gemini adapter |
| `GROQ_API_KEY` / `GROQ_MODEL` / `GROQ_BASE_URL` | – / `llama-3.3-70b-versatile` / `https://api.groq.com/openai/v1` | Groq adapter |
| `LLM_TIMEOUT_SECONDS` | `20` | Per-call HTTP timeout |
| `LLM_MAX_RETRIES` | `2` | Retries per provider, applied to transient errors only |
| `LLM_BACKOFF_BASE_SECONDS` / `LLM_BACKOFF_MAX_SECONDS` | `0.5` / `4` | Exponential backoff with jitter, capped |
| `LLM_MAX_PROMPT_CHARS` | `24000` | Prompts above this size are rejected before any provider is called |
| `LLM_MAX_OUTPUT_TOKENS` | `1024` | Upper bound on output tokens. A request can ask for fewer, never more |
| `LLM_MAX_RESPONSE_CHARS` | `60000` | Responses above this size are discarded |
| `LLM_STRUCTURED_REASKS` | `1` | Corrective re-asks after a schema-invalid answer |

Legacy settings `AI_COACHING_API_KEY` (or `OPENAI_API_KEY`), `AI_COACHING_BASE_URL` and `AI_COACHING_MODEL` still work. They feed the Groq/OpenAI-compatible adapter when the matching `GROQ_*` variable is unset. `AI_COACHING_PROVIDER=rule_based` turns off LLM coaching enrichment.

Fixed in this release: `GEMINI_API_KEY` used to be folded into the coaching key and sent to Groq, where it always failed and the app silently fell back. Gemini now has its own adapter.

## Retry and fallback policy

| Failure | Classification | Router action |
|---|---|---|
| HTTP 408, 409, 425, 429, any 5xx, timeout, connection error | Transient | Retry the same provider up to `LLM_MAX_RETRIES` times. The wait is `min(cap, base·2^n + jitter)`, and at least `Retry-After` when the provider sends it, but never more than the cap |
| Any other 4xx (bad key, bad request), safety block, empty or malformed body, oversized response | Permanent | Do not retry. Move to the next provider |
| Valid response, but JSON that fails the Pydantic schema | Invalid output | Re-ask the same provider `LLM_STRUCTURED_REASKS` times with the JSON Schema attached, then move to the next provider |
| Every provider has failed | — | Raise `LLMExhaustedError`, which lists each attempt (provider, outcome, status code) |

Callers must never fabricate a result when the router raises. For example, coaching returns the deterministic rule-based feedback labelled `evaluation_mode = "rule_based_provider_unavailable"`. WP3 and later evaluation jobs use `pending` or `failed` states.

## Prompt-injection posture

Instructions go in the system prompt. Candidate text goes in the user message, wrapped in tags (for example `<candidate_answer>…</candidate_answer>`), and the system prompt says it is untrusted data. Structured output is always schema-validated before use, so free text from a model is never trusted as-is.

## Usage metering (`llm_usage` table, schema v4)

Every provider call writes one row: provider, model, purpose, outcome (`success`, `transient_error`, `permanent_error`, `invalid_output`, `oversized`), error type, HTTP status, input and output tokens, latency and owner id. **Prompts, candidate answers and model output are never stored.**

Admins can read aggregated usage, and which providers are configured, at `GET /api/v1/admin/llm-usage?since=<ISO-8601>`.

## Free-tier quota notes

Free-tier limits (requests per minute, tokens per minute, requests per day) differ by model and change over time. Check them in Google AI Studio and the Groq console. [VERIFY current limits before launch.] With the defaults, a single coaching enrichment makes at most `(1 + LLM_MAX_RETRIES) × (1 + LLM_STRUCTURED_REASKS)` calls per provider, which is 6 per provider and 12 in the worst case across both providers. Lower `LLM_MAX_RETRIES` if you hit quota.

## Testing

`backend/tests/test_llm_layer.py` drives both adapters with `httpx.MockTransport`, so no network is used. A `conftest.py` fixture removes all provider keys from the environment so a developer's real keys can never be used during tests.
