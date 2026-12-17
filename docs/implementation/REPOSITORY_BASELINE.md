# Repository Baseline — Interview Practice Coach

| Item | Value |
|---|---|
| Document | Phase 1 audit baseline (pre-implementation) |
| Audited commit | `da21b5e` (`main`, merge of PR #1 `deployment/beta`) |
| Audit date | 2026-12-17 |
| Working tree at audit | Clean (`git status`: nothing to commit) |
| Unmerged remote work | `origin/deployment/beta` is 1 commit ahead of `main` (`9033d7f` — adds `websockets>=12.0`, WS cold-start fallback guard, deployment doc updates); merged in WP0 |
| Scope | Backend, frontend, config, persistence, CI, Docker, Render/Cloudflare deployment, tests, docs |

Status legend: **Working** · **Partial** · **Simulated/Heuristic** · **Disconnected** · **Broken** · **Missing**. Items marked **[VERIFY]** were not confirmed against an external system during this audit.

---

## 1. Architecture and data flow

### 1.1 Stack (as built)

| Layer | Technology | Notes |
|---|---|---|
| Frontend | React 18.3, TypeScript 5.6, Vite 6, `lucide-react` | No router library (tab state in `App.tsx`), no state library, no test runner, plain CSS (`App.css`, 2,064 lines) |
| Backend | FastAPI, Pydantic v2, Uvicorn (1 worker) | Modular routers under `/api/v1`; settings via env (`app/config.py`, frozen dataclass, re-read per request) |
| Persistence | SQLite (WAL) locally; PostgreSQL (Neon) via `psycopg` 3 + `psycopg_pool` | Raw SQL, repository pattern, `?`→`%s` placeholder adaptation; **no ORM, no Alembic** |
| Speech | `faster-whisper` (tiny, int8, CPU, VAD filter on) or external OpenAI-compatible Whisper API (Groq) | Provider protocol in `pipeline/transcription_provider.py`; semaphore-bounded concurrency |
| Analytics | scikit-learn PCA + K-Means, longitudinal regressions | `pipeline/analytics.py` |
| Visual | Backend geometric feature computation from client-sent landmark frames | Frontend extraction **disabled**; no MediaPipe dependency present |
| Coaching | Regex STAR detector + word-count clarity + threshold delivery advice; optional single OpenAI-compatible LLM call | `pipeline/coaching_engine.py` |
| Deployment | Render Free (backend, 512 MB), Cloudflare Pages (frontend), Neon Free (Postgres); Dockerfiles + compose | `render.yaml`, `docs/deployment.md` |
| CI | GitHub Actions: ruff lint+format, pytest, `tsc && vite build`, Docker image builds | `.github/workflows/ci.yml` |

### 1.2 Data flow (current)

```
Browser (RecordingStudio / MockInterviewStudio)
  ├─ MediaRecorder (webm) ──► POST /api/v1/audio/analyze ──► validate ext/MIME/magic ─► temp file
  │                                                         └► transcribe (local Whisper | Groq) ─► word timestamps
  │                                                         └► compute_audio_metrics (WPM, fillers, pauses) ─► response
  ├─ POST /api/v1/sessions (transcript + metrics) ──► SessionRepository ─► sessions / audio_metrics / visual_metrics / feature_vectors
  ├─ (optional) WS /api/v1/ws/practice ─► buffer audio chunks + landmark frames ─► live alerts ─► finalize: transcribe + persist
  ├─ GET /api/v1/coaching/sessions/{id} ─► rule-based STAR/clarity/delivery (+ optional LLM enrichment) — recomputed on every call, NOT persisted
  └─ GET /api/v1/sessions/analytics/summary ─► PCA / K-Means / trends over owner's feature vectors
```

**Key structural fact:** the unit of persistence is a single *recording* (`sessions` row). There is **no Interview, Question-instance, Answer, Evaluation, Resume, Profile or Job-context entity**. The "mock interview" is a client-side loop that saves each answer as an independent session whose only link to the interview is a title string (`"[Track - Q2] <question>"`).

---

## 2. Feature status inventory

### 2.1 Working (verified by passing tests and/or build)

| Feature | Evidence |
|---|---|
| Email/password registration and login (PBKDF2-SHA256 200k, HMAC-signed bearer token with expiry) | `api/auth.py`, `security.py`; `test_free_tier_migration_and_isolation.py` |
| Invite-code gated registration (`BETA_ACCESS_TOKEN`) | same |
| Per-owner isolation of sessions, analytics, coaching, WS persistence (`owner_id` on every query) | `session_repository.py`; isolation tests |
| Audio upload validation: extension, MIME allow-list, magic-byte header check, size limit, temp-file cleanup + startup sweep | `audio_validator.py`, `main.py`; `test_audio_api.py` |
| Transcription with word timestamps (local Whisper or external API), bounded concurrency | `audio_transcriber.py`, `transcription_provider.py` |
| Deterministic audio metrics: WPM, articulation rate, pauses (count/avg/longest), filler counts | `audio_features.py`; `test_audio_features.py` |
| Session CRUD with cascading delete, pagination | `api/sessions.py`; `test_sessions_persistence.py` (22 tests) |
| PCA/K-Means/trend analytics | `analytics.py`; `test_analytics.py` |
| SQLite ↔ PostgreSQL dual-dialect persistence + one-shot data migration script | `database.py`, `scripts/migrate_sqlite_to_postgres.py` |
| WebSocket practice stream with origin check, auth, bounded buffers, ping/pong, final report | `api/streaming.py`, `streaming_session.py`; `test_streaming.py` |
| Static question bank (18 questions, 4 categories) + curated/custom mock tracks | `question_bank.py`; `test_questions.py` |
| Health and readiness endpoints | `api/health.py`; `test_health.py` |
| Frontend production build | `tsc && vite build` passes |

### 2.2 Partial, simulated, disconnected or broken

| Area | Status | Finding |
|---|---|---|
| Answer evaluation | **Simulated/Heuristic** | STAR = regex phrase matching (25 pts per component); "clarity" = word count + filler density. No semantic or technical-correctness judgement. Labelled `rule_based_beta`, `is_verified_scoring=False`. |
| LLM coaching enrichment | **Partial / non-compliant with new rules** | One synchronous `httpx` call to an OpenAI-compatible endpoint. Any failure silently falls back to heuristic output (provider failure must be explicit/pending, not success-shaped). No retry/backoff, no schema validation beyond `json.loads`, no usage logging. |
| LLM config | **Broken (latent)** | `config.py` accepts `GEMINI_API_KEY`/`OPENAI_API_KEY` as the coaching key but always posts to `AI_COACHING_BASE_URL` (default Groq). A Gemini key alone is sent to Groq and fails → silent fallback. |
| Evaluation persistence | **Missing** | Coaching is recomputed on each GET; no stored evaluation, rubric version, provider/model metadata, or history. |
| Mock interview | **Disconnected** | Client-side sequencing only; no server-side interview state machine; answers linked by title string. |
| Voice mode | **Partial** | Record → batch transcribe works. No TTS for questions, no turn-taking, no interruption handling. WS "streaming" buffers audio and transcribes only at `stop`. |
| Text answer mode | **Missing** | All flows require audio. |
| Visual / presentation | **Disconnected** | Backend `visual_features.py` + `/visual/analyze` exist and are tested with synthetic frames, but frontend landmark extraction is disabled; no MediaPipe Tasks Vision dependency. No consent record. |
| Filler detection | **Partial (accuracy risk)** | Lexicon counts `so`, `like`, `right`, `kind of`, `sort of`, `actually`, `literally`, `i mean` unconditionally → false positives in normal speech. |
| Fairness of visual feedback | **Non-compliant with v2 spec** | UI labels gaze ratio "Eye Contact"; coaching advice penalises <65% centred gaze and head movement. |
| WebSocket | **Partial** | Has auth, origin check, size caps, ping. Missing: versioned event schema, server heartbeats/timeouts, reconnection/resume, backpressure, sequence numbers, terminal-state contract. Token passed in query string (`?token=`). Empty `Origin` header accepted. |
| `deployment/beta` fix | **Unmerged at audit** | `websockets>=12.0` missing on `main` (merged by WP0). |

### 2.3 Missing (required by master prompt / v2 acceptance spec)

| Spec module | Present? |
|---|---|
| M01 Auth: roles/RBAC, logout/revocation, password recovery, account disable, login rate-limit | **Missing** |
| M02 Candidate profile | **Missing** |
| M03 Resume intelligence | **Missing** |
| M04 Job & career context | **Missing** |
| M05 Competency framework | **Missing** |
| M06 Interview configuration | **Missing** (only track selection) |
| M07 Interview templates | **Missing** (tracks are hard-coded lists) |
| M08 Question bank management | **Partial** — 18 in-code questions; no role, skills, concepts, rubric, provenance, lifecycle |
| M09 AI question generation | **Missing** |
| M10 Adaptive orchestration | **Missing** |
| M11 Text interview engine | **Missing** |
| M12 Voice interview engine | **Partial** |
| M13 Coding interview | **Missing** |
| M14 System design interview | **Partial** — questions exist; no rubric evaluation |
| M15 Semantic evaluation + benchmark | **Missing** |
| M16 Communication analysis | **Working core**, needs filler-context fix, NOT_ASSESSED states |
| M17 Professional presentation | **Disconnected** |
| M18 Reports | **Partial** — per-recording only |
| M19 Skill gap · M20 Coaching plan · M21 Recommendations | **Missing** |
| M22 History & progress | **Partial** — per-recording history |
| M23 Dashboards | **Partial** — candidate analytics only |
| M24 AI provider management | **Missing** |
| M25 Prompt & rubric management | **Missing** |
| M26 System administration | **Missing** |
| M27 Organisations | **Missing** |
| M28 Background jobs / notifications | **Missing** |
| M29 Privacy & data governance | **Partial** — per-session delete only |
| M30 Audit, monitoring, ops | **Partial** — health/readiness; no audit log, no correlation IDs (added in WP0), no provider monitoring |

---

## 3. Reusable modules and contracts (preserve)

| Module | Reuse for |
|---|---|
| `security.get_current_owner`, `verify_websocket_access`, PBKDF2/HMAC helpers | All new protected routers |
| `storage/database.py` (`Database`, `ConnectionAdapter`, migration registry) | New tables via numbered migrations (dual dialect) |
| `SessionRepository` pattern | Template for new repositories |
| `pipeline/transcription_provider.py` | Pattern for the LLM provider layer |
| `audio_validator.save_and_validate_upload` | Generalise for PDF/DOCX resume upload |
| `audio_features.compute_audio_metrics` | Communication metrics |
| `visual_features.py` + `/visual/analyze` | Server aggregation of browser MediaPipe observations |
| `analytics.py` | Progress dashboards |
| `question_bank.py` + `/questions` API | Seed data for DB-backed bank |
| `StreamingSession` + WS endpoint | Voice turn transport |
| Frontend `services/api.ts`, `types/index.ts`, `RecordingStudio`, `SessionDetailView` | Extend, don't fork |

Public contracts to preserve: all `/api/v1/*` paths and response models, WS message types in `models/streaming.py`, `/health`, `/health/ready`.

---

## 4. Database and migration constraints

1. Hand-rolled migrations (`CURRENT_SCHEMA_VERSION = 2`); DDL duplicated across SQLite and PostgreSQL statement lists. New tables must be added to both and to `check_health()`.
2. Dialect-neutral types by convention: `TEXT` ISO-8601 timestamps, `INTEGER` booleans, JSON as `TEXT`.
3. PostgreSQL `executescript` splits on `;` — keep DDL simple.
4. Schema runs at startup (and lazily for sleeping Neon); migrations must be idempotent and additive.
5. `scripts/migrate_sqlite_to_postgres.py` enumerates tables explicitly — extend for every new table.
6. Ownership enforced in SQL (`WHERE owner_id = ?`). Client-supplied `session_id` collision with another owner returns 409 (minor existence oracle).

---

## 5. Frontend / backend integration gaps

| Gap | Impact |
|---|---|
| No setup flow (role, company, JD, resume, type, difficulty, mode) | Core v2 journey cannot start |
| No interview entity; mock interview stitched by title | No interview-level report, resume, or adaptive flow |
| Coaching fetched on view, not persisted | Pending/retry/versioned states impossible |
| Visual extraction disabled while backend expects frames | Presentation category always empty |
| No text-answer input | Text mode missing |
| No TTS | Voice questions not spoken |
| No router | No deep links/refresh recovery for an in-progress interview |
| No frontend tests | Frontend criteria cannot be marked PASSED without a test runner (needs approval) |

---

## 6. Dependencies and technical debt

| # | Item | Severity |
|---|---|---|
| D1 | `frontend/node_modules/` committed (1,449 files incl. Windows binaries), not ignored — fixed in WP0 | High |
| D2 | `websockets` fix only on `deployment/beta` — fixed in WP0 | High |
| D3 | Lower-bound-only requirements, no lock file; dev tools mixed with runtime — split in WP0 | Medium |
| D4 | PyAV monkey-patch in `main.py` for faster-whisper | Low |
| D5 | `load_settings()` re-parsed per request | Low |
| D6 | Synchronous LLM call inside request thread (15 s timeout) | Medium |
| D7 | `file:///c:/...` links in docs — fixed in WP0 | Low |
| D8 | CI Python 3.11 only — matrix added in WP0 | Low |
| D9 | Duplicated DDL across dialects | Medium |
| D10 | Render Free 512 MB; tiny Whisper peaks ~352 MB | High (capacity) |

Licence note: PyMuPDF is AGPL-3.0 — not used. Approved instead: `pypdf` (BSD-3), `python-docx` (MIT); `@mediapipe/tasks-vision` (Apache-2.0) proposed for browser landmarks.

---

## 7. Test and quality baseline (audit environment)

| Check | Command | Result |
|---|---|---|
| Backend tests | `cd backend && pytest -q -p no:cacheprovider` | **95 passed, 1 skipped** |
| Skipped test | `test_deployment_readiness.py` real Whisper model load | Skipped: model download blocked by sandbox network — environment limitation |
| Lint | `ruff check .` | All checks passed |
| Format | `ruff format --check .` | 53 files already formatted |
| Frontend | `npm ci && npm run build` | Pass — JS 242 kB (70 kB gzip) |
| Frontend tests | — | None exist |
| Docker builds | — | Not run (no Docker daemon in audit sandbox) |
| PostgreSQL path | — | Not run against live Postgres [VERIFY] |

Baseline failures: **none** in executed checks.

---

## 8. Security and privacy risks

| # | Risk | Severity |
|---|---|---|
| S1 | Stateless HMAC tokens (24 h); no logout revocation, no account disable, no role claim | High |
| S2 | `AUTH_SECRET` falls back to `BETA_ACCESS_TOKEN` — a leaked invite code can forge user tokens | High |
| S3 | No rate limiting on login/register | High |
| S4 | WS token in query string → appears in access logs | Medium |
| S5 | WS accepts requests with no `Origin` header (auth still applies) | Low |
| S6 | Validation error handler echoes `exc.errors()` (may echo input) | Low |
| S7 | Plaintext transcripts; no retention policy, export, or account deletion (DPDP Act 2023) | Medium |
| S8 | No consent records for mic, camera, or external AI processing | Medium |
| S9 | Gaze-centring treated as positive delivery signal — fairness risk | Medium |
| S10 | Public `/demo/overview` (synthetic content only) | Low |
| S11 | Token in `sessionStorage` (XSS-readable) | Low |

---

## 9. Implementation order

WP0 Hygiene → WP1 Auth hardening → WP2 LLM provider layer → WP3 Interview core (text) → WP4 Job context + resume + profile → WP5 Question bank v2 → WP6 Rubric evaluation + benchmark → WP7 Adaptive orchestrator → WP8 Voice + WS v2 → WP9 Presentation → WP10 Reports/history/skill gap → WP11 Governance + acceptance. Details in [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md).
