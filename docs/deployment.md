# Free-Tier Deployment Guide — Cloudflare Pages + Render Free + Neon PostgreSQL

This guide details the **₹0/month** staging/beta deployment architecture for **Interview Practice Coach**.

---

## 1. Free-Tier Architecture Overview

```
+------------------------------------+        HTTPS / WSS        +------------------------------------+
|       Cloudflare Pages (₹0)        | ------------------------> |         Render Free (₹0)           |
|  Vite + React SPA                  |                           |  FastAPI + Uvicorn (--workers 1)   |
|  - VITE_API_BASE_URL               |                           |  - 512 MB RAM, 0.1-0.5 shared vCPU |
|  - VITE_WS_BASE_URL                |                           |  - Ephemeral disk (/tmp uploads)   |
|  - SPA fallback + _headers         |                           |  - Local tiny Whisper or Groq API  |
+------------------------------------+                           +-----------------+------------------+
                                                                                   |
                                                                    PostgreSQL SSL | (psycopg_pool)
                                                                                   v
                                                                 +------------------------------------+
                                                                 |     Neon PostgreSQL Free (₹0)      |
                                                                 |  - Persistent sessions & users     |
                                                                 |  - Scale-to-zero + pre-ping pool   |
                                                                 +------------------------------------+
```

---

## 2. Measured Resource Profile (Render Free 512 MB Limit)

Measured locally on Python 3.13 (`backend/.venv`):
- **Base Python process**: `14.0 MB` RSS
- **FastAPI + Scikit-learn + NumPy + Pandas imported**: `165.9 MB` RSS
- **After loading `faster-whisper` (`tiny`, `int8`)**: `264.6 MB` RSS (`352.0 MB` peak RSS)
- **During/after transcription (1s WAV)**: `285.8 MB` RSS (`352.0 MB` peak RSS)

**Implications for Render Free (512 MB RAM):**
- `tiny` (`int8`, `WHISPER_CPU_THREADS=1`, `MAX_CONCURRENT_TRANSCRIPTIONS=1`, `MALLOC_ARENA_MAX=2`) runs close to the ceiling (~352 MB peak). Longer audio or concurrent requests risk OOM.
- `LOW_MEMORY_MODE=true` blocks local Whisper models larger than `base`/`base.en` (`small`/`medium`/`large*` exceed 512 MB).
- For fastest latency and near-zero RAM spikes on Render Free, configure an optional free-tier external transcription key (e.g., Groq Whisper `TRANSCRIPTION_API_KEY` + `TRANSCRIPTION_PROVIDER=auto` and optionally `ENABLE_LOCAL_WHISPER=false`).

---

## 3. Neon PostgreSQL Setup & Data Migration

1. Create a free project on [Neon](https://neon.tech).
2. Copy the pooled or direct PostgreSQL connection string:
   `postgresql://USER:PASSWORD@ep-xxxx.REGION.aws.neon.tech/neondb?sslmode=require`
3. Tables (`users`, `sessions`, `audio_metrics`, `visual_metrics`, `session_feature_vectors`, `schema_migrations`) initialize automatically at FastAPI startup (and lazily retry on first request if Neon was sleeping).
4. **Migrate Existing Local SQLite Data to Neon** (idempotent `ON CONFLICT DO NOTHING`):
   ```bash
   cd backend
   python -m scripts.migrate_sqlite_to_postgres \
     --sqlite-path ./practice_coach.db \
     --postgres-url "postgresql://USER:PASSWORD@ep-xxxx.neon.tech/neondb?sslmode=require"
   ```
   Use `--dry-run` first to verify row counts before writing.

---

## 4. Render Free Backend Setup

1. Create a **New Web Service** on Render linked to your GitHub repo (or deploy via [render.yaml](../render.yaml)):
   - **Root Directory**: `backend`
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
   - **Health Check Path**: `/health/ready`
2. Configure **Environment Variables** in Render (secrets only on backend):
   - `ENVIRONMENT=staging` (or `production`, which automatically enables `LOW_MEMORY_MODE=true` and disables `/docs`)
   - `DATABASE_URL=<neon-postgresql-url>`
   - `ALLOWED_ORIGINS=https://<your-project>.pages.dev,https://<your-worker>.workers.dev`
   - `AUTH_SECRET=<openssl rand -hex 32>` (**required** for user accounts; the server refuses to issue user tokens without it)
   - `BETA_ACCESS_TOKEN=<invite-passcode>`
   - `ALLOW_UNAUTHENTICATED_ACCESS=false`
   - `ALLOW_OPEN_REGISTRATION=false` (requires `BETA_ACCESS_TOKEN` as invite code to create accounts)
   - `ADMIN_EMAILS=<you@example.com>` (accounts promoted to admin on register/login; every promotion is written to `audit_log`)
   - `LOW_MEMORY_MODE=true`, `WHISPER_MODEL_SIZE=tiny`, `WHISPER_CPU_THREADS=1`, `MAX_CONCURRENT_TRANSCRIPTIONS=1`, `MALLOC_ARENA_MAX=2`, `OMP_NUM_THREADS=1`
   - Optional external free APIs: `TRANSCRIPTION_API_KEY`, `GEMINI_API_KEY` (primary LLM), `GROQ_API_KEY` (fallback LLM). See [providers.md](providers.md) for model IDs, retry/fallback policy and quotas.

---

## 5. Cloudflare Pages / Workers Frontend Setup

1. Create a **Pages** project (or **Workers & Pages** Git build) on Cloudflare connected to your GitHub repository:
   - **Production branch**: `deployment/beta` (or `main` once merged)
   - **Root directory / Build path**: `frontend` (or `/frontend` in Workers Builds)
   - **Build command**: `npm ci && npm run build`
   - **Build output directory** (Pages) / **Deploy command** (Workers): `dist` / `npx wrangler deploy`
   - Workers Builds reads [frontend/wrangler.jsonc](../frontend/wrangler.jsonc): it serves `dist` as static assets with single-page-app fallback. Its `name` must match the Worker's name in the dashboard (`interview-practice-coach`); change both together. Without this file `wrangler deploy` fails with "Missing entry-point to Worker script or to assets directory".
   - **Building from the repository root also works** (Root directory left empty, as when the dashboard setting does not apply): the root [package.json](../package.json) has no dependencies and an empty [package-lock.json](../package-lock.json), so `npm ci && npm run build` succeeds and its `build` script runs `npm ci` and `npm run build` inside `frontend/`. The root [wrangler.jsonc](../wrangler.jsonc) then deploys `frontend/dist` with the same settings. Keep both wrangler files in step.
   - **Deploy commands**: the production branch (`main`) must deploy with `npx wrangler deploy`. `npx wrangler preview` only creates a Preview deployment (open beta) and never updates the live site, so use it, if at all, as the **Non-production branch deploy command**. Both wrangler files carry an empty `"previews": {}` block, which `wrangler preview` requires; without it the command fails with "Your Wrangler configuration is missing a `previews` block".
2. Set **Build Variables** (public values only — **no secrets**, under **Settings → Builds → Build variables** on Workers or **Environment variables** on Pages):
   - `VITE_API_BASE_URL=https://<your-render-service>.onrender.com`
   - `VITE_WS_BASE_URL=wss://<your-render-service>.onrender.com`
3. SPA routing fallback comes from `not_found_handling` in frontend/wrangler.jsonc (Workers) or the default index.html fallback (Pages). Do not add a `_redirects` file with `/* /index.html 200`: Workers rejects it as an infinite loop (error 100324). [frontend/public/_headers](../frontend/public/_headers) configures security headers and `Permissions-Policy: camera=(self), microphone=(self)`.

---

## 6. Known Free-Tier & Beta Limitations

1. **Render Cold Starts**: Render Free sleeps after 15 minutes of no traffic; first request after idle takes ~30–50 seconds.
2. **Neon Compute Wake-Up**: Neon Free auto-suspends after ~5 minutes of inactivity; the pool uses pre-ping (`check_connection`) and returns `503` cleanly if temporarily unreachable.
3. **Ephemeral Render Disk**: Audio files are stored strictly in transient temp files (`/tmp`) and unlinked immediately after metric extraction; raw audio/video is never retained.
4. **Auth Scope**: PBKDF2 passwords + signed HMAC tokens bound to `users.token_version`, so logout, password change, role change and account disable revoke every outstanding token. Roles: `candidate`, `admin` (admin API under `/api/v1/admin`, audited). Login/register are rate limited in-process (one Uvicorn worker; use a shared store if you scale out). WebSocket clients send the token in the first frame (`?auth=message`), not the URL; `?token=` is still accepted for older clients. Email verification and self-service password reset are **not** implemented (need an email provider).
5. **Disabled Client Webcam Landmarks & Heuristic Coaching**: Synthetic visual landmarks were removed; coaching falls back to deterministic STAR rules when no external AI key is set.
