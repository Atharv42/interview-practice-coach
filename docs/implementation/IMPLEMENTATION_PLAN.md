# Implementation Plan — Interview Practice Coach v2

Companion to [`REPOSITORY_BASELINE.md`](REPOSITORY_BASELINE.md). Status: **R1 scope approved 2026-12-17**; delivered one work package per PR, each reviewed before the next starts.

## 0. Guiding decisions

| # | Decision | Rationale |
|---|---|---|
| G1 | Modular monolith; new bounded modules under `backend/app/` (`llm/`, `resume/`, `jobctx/`, `interview/`, `evaluation/`) | Spec mandate; fits 1-worker Render |
| G2 | Extend hand-rolled migrations with a numbered registry; no Alembic in R1 | Preserve existing framework, no new dep |
| G3 | DB-backed job table + in-process async worker for evaluations (no Redis/Celery in R1) | Render Free has no worker dyno; survives restart via `pending` rows re-queued at startup |
| G4 | LLM adapters over `httpx` (already a dep), not vendor SDKs | Smaller footprint, uniform retry/timeout control |
| G5 | Resume parsing: `pypdf` (BSD-3) + `python-docx` (MIT); **not PyMuPDF (AGPL-3.0)** | Licence safety |
| G6 | Video: `@mediapipe/tasks-vision` in browser; only derived, time-windowed observations reach the server | Privacy + 512 MB RAM |
| G7 | Coding: **reasoning-only mode** in R1 (no code execution); sandboxed execution deferred | Secure isolation is not achievable on Render Free; spec AC-CI-012 allows explicit reasoning-only mode |
| G8 | Text mode ships before voice; both call the same orchestrator service | De-risks the core engine |
| G9 | Release split: **R1** = candidate journey (M01–04, 06, 08–12, 14–18, 22, 24, 28–30 core); **R2** = admin/enterprise (M05, 07, 13-execution, 19–21 full, 23 admin, 25 UI, 26, 27) | Scope is ~2× a single release; R2 criteria marked deferred, not PASSED |

## 1. Work packages

Effort = senior full-stack person-days (estimate, ±30%).

| WP | Title | Key deliverables | Depends on | Effort |
|---|---|---|---|---|
| WP0 | Hygiene & baseline lock | Merge `deployment/beta` (websockets); untrack `frontend/node_modules` + `.gitignore`; split `requirements-dev.txt`; migration registry; request-ID middleware; CI Python 3.11+3.13 matrix | — | 3 |
| WP1 | Auth hardening | `users.role`, `users.status`, `users.token_version` (revocation/logout/disable); mandatory separate `AUTH_SECRET` in prod; login/register rate limit; WS auth via first-message token (drop query string); admin dependency | WP0 | 5 |
| WP2 | LLM provider layer | `app/llm/`: `LLMProvider` protocol, `GeminiProvider`, `GroqProvider`, router with capability check, bounded exponential backoff on 429/5xx/timeouts only, fallback on transient errors, typed `LLMExhaustedError`; Pydantic structured-output validation + bounded re-ask; request/response size caps; `llm_usage` table (provider, model, tokens, latency, outcome — no prompts/PII); config-driven model IDs; `docs/providers.md` | WP0 | 6 |
| WP3 | Interview domain core | Tables: `interviews`, `interview_turns` (question instance + provenance), `answers`, `evaluations` (versioned), `jobs`; state machine (`draft→active→completed/abandoned`), idempotency keys on answer submit, optimistic lock on turn transitions; `/api/v2/interviews` endpoints; text-mode UI (setup → question → answer → pending/ready) | WP1, WP2 | 8 |
| WP4 | Job context, resume, profile | `jobctx` service (role mandatory; company/JD optional; JD parse → responsibilities, required/preferred skills; company facts flagged `verified=false` unless sourced); resume upload (ext+MIME+magic, size cap, temp cleanup), text extraction, deterministic section/skills parse + optional LLM structuring, provenance per field (`extracted`/`user_entered`/`user_verified`), correction API that prevents stale re-extraction; resume reuse + delete; profile CRUD; setup UI | WP2, WP3 | 10 |
| WP5 | Question bank v2 + generation | DB-backed `questions` seeded from current 18 (IDs preserved); metadata: role, skills, competencies, difficulty, type, expected concepts, rubric ref, time, provenance, lifecycle; generator using job context + profile with grounding guards (no fabricated experience/company claims); exact + near-duplicate filter (normalised text + token Jaccard; embeddings deferred); fallback to approved bank with provenance on provider failure; `/questions` v1 kept compatible | WP2, WP4 | 7 |
| WP6 | Rubric evaluation + benchmark | Versioned rubric configs (technical, coding-reasoning, system design, behavioral, HR); `EvaluationResult` schema (dimension scores, overall, strengths, weaknesses, missing concepts, incorrect claims, transcript evidence, deduction rationale, improved sample answer labelled as example, confidence, warnings, rubric version, provider/model); prompt-injection hardening (candidate text delimited, never instructions); async job with retry → `pending`/`failed` never fabricated; idempotent retry endpoint; `tests/fixtures/eval_benchmark/*.jsonl` (≥40 labelled cases across 5 types incl. incorrect, partial, valid-alternative, insufficient-evidence) run against recorded/mock provider responses; existing rule-based coaching retained as *structure hints* only | WP2, WP3 | 12 |
| WP7 | Adaptive orchestrator | Interview plan from template/defaults; explicit next-action decision (`next_question`/`follow_up`/`clarify`/`end`) with logged reason derived from objectives, evaluation, missing concepts, time left, prior turns; difficulty bounds; follow-up limit; coverage tracking; handles pending evaluation (proceed on plan, don't block); clarification requests from candidate | WP3, WP5, WP6 | 8 |
| WP8 | Voice mode + WS v2 + communication fixes | TTS abstraction (browser `speechSynthesis` default; server TTS optional later); voice turn = record → existing transcription → same orchestrator; silence/no-speech → explicit `no_speech` (no fabricated transcript); WS v2 envelope (`v`, `seq`, `type`, terminal states), server heartbeat + idle timeout, reconnect with `resume_token`, backpressure via bounded queue + `slow_down`; v1 WS kept; filler detection context rules (`like`/`so`/`right` only counted in filler positions), `NOT_ASSESSED` metric states | WP7 | 10 |
| WP9 | Professional presentation | Consent modal + per-session consent record (policy version); MediaPipe Tasks Vision in browser (lazy-loaded, off by default); windowed observations (head orientation, framing, hand visibility/movement, stability) with quality/uncertainty; server aggregation via existing `visual_features`; rename category to "Professional Presentation & Non-verbal Communication"; remove "Eye Contact" label and gaze-based penalties; `not_assessed` when off; never affects semantic scores | WP3 | 8 |
| WP10 | Reports, history, skill gap, coaching plan | Interview-level report (assessed vs unassessed competencies, evidence links, pending flags, rubric versions); history grouped by interview with resume of eligible interviews; skill gap (declared vs extracted vs assessed, with provenance; unassessed ≠ deficient); coaching plan generated from evidence, provider failure keeps prior plan | WP6, WP7 | 10 |
| WP11 | Governance, ops, docs, acceptance | Account data export + account deletion; retention job (temp files, resumes); provider-payload minimisation (PII redaction of email/phone before LLM); audit log for admin/config changes; provider/job monitoring endpoints; docs set (env, providers, quotas, resume privacy, job context, rubrics, video fairness, WS events, migration/deploy, tests/benchmark); `MODULE_ACCEPTANCE_CRITERIA.md`, `ACCEPTANCE_TEST_MATRIX.md`, `ACCEPTANCE_VERIFICATION_REPORT.md` | all | 8 |
| | **R1 total** | | | **≈ 95 pd (~19 person-weeks)** |
| R2 | Admin & enterprise | Competency framework CRUD + versioning, template management, prompt/rubric admin UI with publish/rollback, system admin, organisations, admin dashboards incl. provider cost, coding sandbox execution | R1 | ≈ 45 pd (estimate) |

## 2. Files and modules likely to change

| Area | Existing files touched | New |
|---|---|---|
| Config | `app/config.py`, `.env.example`, `backend/.env.example`, `render.yaml`, `docker-compose.yml` | — |
| Security | `app/security.py`, `app/api/auth.py`, `storage/user_repository.py` | rate limiter util |
| DB | `storage/database.py`, `scripts/migrate_sqlite_to_postgres.py` | repositories for new entities |
| LLM | `pipeline/coaching_engine.py` (route LLM call through new layer; remove silent fallback) | `app/llm/{base,gemini,groq,router,schemas,usage}.py` |
| Domain | `api/questions.py`, `pipeline/question_bank.py`, `api/streaming.py`, `pipeline/streaming_session.py`, `pipeline/audio_features.py`, `pipeline/visual_features.py`, `main.py` (router registration) | `app/resume/`, `app/jobctx/`, `app/interview/` (orchestrator, state machine), `app/evaluation/` (rubrics, evaluator, jobs) |
| Frontend | `App.tsx`, `services/api.ts`, `types/index.ts`, `RecordingStudio.tsx`, `MockInterviewStudio.tsx`, `SessionDetailView.tsx`, `SessionHistory.tsx`, `App.css` | `InterviewSetup.tsx`, `ResumeReview.tsx`, `InterviewRunner.tsx` (text/voice), `InterviewReport.tsx`, `ConsentDialog.tsx`, `presentation/` (MediaPipe worker) |
| Tests | existing suites kept green | per-WP suites listed in §4 |

## 3. Migration and backward compatibility

- Schema v3+ via additive, idempotent migrations on both dialects; no column drops or renames in R1. Existing `sessions` rows remain valid "legacy practice recordings"; new `answers` may reference a `session_id` for audio metrics reuse.
- `/api/v1/*` endpoints unchanged; new interview APIs under `/api/v2/interviews` (or `/api/v1/interviews` if preferred — decision point).
- WS v1 message types retained; v2 negotiated via `?v=2` / first `hello` message.
- Current rule-based coaching response stays available on `/coaching/*`; its `evaluation_mode` will report explicit `provider_unavailable` instead of silently returning heuristics when LLM enrichment was requested and failed.
- `scripts/migrate_sqlite_to_postgres.py` extended per new table; dry-run tested.

## 4. Test strategy

| Layer | Approach |
|---|---|
| Unit | Provider retry/backoff/fallback with fake transports (`httpx.MockTransport`); schema validation; state-machine transitions; dedup; filler context rules; resume parsers with fixture PDFs/DOCX (valid, disguised, corrupted, oversized, incomplete) |
| Integration | FastAPI `TestClient` per journey (role-only, resume, JD, provider failure, adaptive follow-up, voice with fixture WAV, camera declined); cross-user isolation tests for every new resource |
| Benchmark | Labelled evaluator fixtures; tests assert schema + label-consistent behaviour (e.g., incorrect → correctness dimension below threshold) using **recorded** provider outputs — no accuracy claims without human-rated comparison |
| DB | Run migration + repository suites on SQLite and on PostgreSQL (CI service container `postgres:16`) |
| Frontend | Proposed: Vitest + React Testing Library (new dev deps — approval needed); Playwright E2E for 3 core journeys |
| Regression | Existing tests stay green at every WP |

## 5. Verification commands

```bash
# backend
cd backend && pip install -r requirements-dev.txt
ruff check . && ruff format --check .
pytest -q
DATABASE_URL=postgresql://... pytest -q -m postgres        # once Postgres CI job is added
python -m scripts.migrate_sqlite_to_postgres --dry-run ...

# frontend
cd frontend && npm ci && npm run build && npm test          # npm test once Vitest is approved
npx playwright test --trace off                             # once E2E is approved

# containers
docker build ./backend && docker build ./frontend
```

## 6. Known risks

| Risk | Mitigation |
|---|---|
| Free-tier LLM quotas (Gemini/Groq) are rate-limited and can change [VERIFY current limits against the provider accounts] | Router + pending evaluations + retry; usage table; documented limits; no "unlimited" claims |
| Model IDs change/deprecate [VERIFY against the Gemini and Groq accounts before configuring] | Model IDs only in env; startup capability probe; fail explicit |
| LLM evaluator reliability | Rubric-anchored prompts, evidence requirement, confidence + insufficient-evidence path, benchmark regression; label as practice feedback, not hiring assessment |
| 512 MB RAM on Render Free | No new in-process ML models; MediaPipe runs in browser; resume parsing libs are pure-Python |
| Render Free cold starts / Neon sleep vs in-process job worker | Jobs persisted; worker resumes `pending` on startup; UI shows pending honestly |
| Scope size vs single release | R1/R2 split (G9) |
| DPDP Act 2023 obligations if launched in India (consent, purpose limitation, data-principal rights) | WP9/WP11 consent records, export, deletion; legal review recommended before public launch [VERIFY] |
