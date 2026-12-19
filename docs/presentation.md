# Professional Presentation & Non-verbal Communication (WP9)

This category replaces the old "Visual Delivery / Eye Contact" metrics.

- It is **optional and off by default**.
- It runs only after the candidate consents, and the analysis happens **in the browser**.
- It **never uses eye contact or gaze**, and it **never changes any answer score**. Semantic
  evaluation and the orchestrator ignore it, and the response carries
  `affects_semantic_scores: false`.

## What is observed

The browser runs MediaPipe Tasks Vision `@mediapipe/tasks-vision` 1.5.0 (Apache-2.0) with two
models:

- Face Landmarker, for head orientation and framing.
- Pose Landmarker lite, for wrists only. It is optional: if it fails to load, hand movement is
  reported as not assessed.

The code is in `frontend/src/services/presentation.ts`.

### Sampling and what is sent

- The face is sampled at 5 fps. Pose runs on every other sample.
- Samples are summarised into **2-second windows**, at most 1,800 per recording.
- Each window holds only aggregates:
  - frame counts;
  - mean yaw, pitch and roll;
  - face centre and height (normalised);
  - head motion;
  - frames with a wrist visible;
  - mean wrist speed.
- No images, video frames or raw landmarks leave the browser.

### Server aggregation

The server (`backend/app/presentation/aggregate.py`) turns the windows into four dimensions:

Each assessed dimension has the level `within_typical_range` or `worth_reviewing`, with a
plain-language observation. Hands are the exception.

| Dimension (key) | Based on | Rule |
|---|---|---|
| Framing (`framing`) | Face centre x within ±0.2, centre y 0.45 ± 0.25, face height 0.15–0.65 | Typical when at least 70% of face windows are in range. Otherwise the text says how (off-centre, too close, too far). |
| Facing the camera (`head_orientation`) | Head yaw and pitch within ±20° (head orientation, not gaze) | Typical when at least 60% of face windows are in range |
| Head stability (`stability`) | Mean head motion per window | Typical up to 0.15 (steady up to 0.06, moderate above that); worth reviewing above 0.15 |
| Hands (`hands`) | Wrist visibility and speed | Descriptive only: `mostly_out_of_view`, `still`, `moderate` or `animated`. Hand movement is never judged good or bad. |

Every dimension carries an **uncertainty**:

- `high` when tracking quality is below 0.7 or there are fewer than 5 face windows;
- `medium` when quality is below 0.85 or there are fewer than 15 face windows;
- `low` otherwise.

The advice text always says these are observations, not a judgement of the person.

### Not assessed

The whole category is `not_assessed`, with a reason, when any of these holds:

| Reason | When |
|---|---|
| `camera_off` | The feature was not turned on, so no observations were sent. This is the default. |
| `consent_missing` | No matching consent: it is missing, belongs to another user, has the wrong context or interview, or uses an outdated policy version. |
| `consent_withdrawn` | The consent was withdrawn. |
| `too_short` | Less than 10 s observed. |
| `face_not_visible` | Fewer than 3 face windows, or the face was present in less than 50% of the time. |
| `low_tracking_quality` | Tracking quality was below 0.35. |

## Consent

- The policy text and version (currently `2026-12-19.v1`) are served by
  `GET /api/v2/presentation/policy`.
- The dialog requires an explicit tick before **Turn on**.
- Consent is per context:
  - practice recordings;
  - one specific interview, with `interview_id`.
- Consent records (`presentation_consents`, schema v10) store only the owner, context,
  interview, policy version and times.
- When the policy version changes, older consents stop matching and the user is asked again.

| Endpoint | Purpose |
|---|---|
| `POST /api/v2/presentation/consents` | Grant consent. `accepted` must be `true`. Returns 201. |
| `GET /api/v2/presentation/consents` | List your consents. |
| `DELETE /api/v2/presentation/consents/{id}?erase=true` | Withdraw consent. With `erase=true`, the stored summaries made under it are replaced by `not_assessed` / `consent_withdrawn`. |
| `POST /api/v2/presentation/sessions/{session_id}` | Attach observations to a saved practice recording, once. Returns 409 `presentation_already_recorded` if one is already attached. |

### Where the data goes

- Voice interview answers send the observations with the voice upload, in the `presentation`
  form field. Malformed input is rejected with 422 `invalid_presentation`, and nothing is stored.
- The summary is stored in `sessions.presentation_json` (schema v10). Voice takes are
  `sessions` rows, so interview answers get theirs through the take.
- Deleting an interview also deletes its consents.

## Removed: gaze and eye contact

- The "Eye Contact" and "Camera Centering" labels are gone.
- The real-time `off_center_gaze` alert is gone.
- So is any coaching text based on gaze.
- `centered_gaze_ratio` is kept in the API only for old records. New data always returns `null`.
- `GET /api/visual/capabilities` lists `eye_gaze_scoring` under `prohibited_features`.

## Model assets and configuration

The WASM runtime and the two models (about 23 MB in total) are **self-hosted** from
`frontend/public/mediapipe/`. That folder is not committed (it is in `.gitignore`).

`frontend/scripts/fetch-mediapipe-assets.mjs` runs before `npm run dev` and `npm run build`. It:

- copies the WASM files from `node_modules/@mediapipe/tasks-vision/wasm`;
- downloads the pinned model versions from `storage.googleapis.com`, verifying their SHA-256;
- skips any file that is already present.

The MediaPipe JavaScript is a separate lazy chunk. It loads only when the user turns the feature
on.

| Variable | Where | Default | Purpose |
|---|---|---|---|
| `MEDIAPIPE_SKIP_ASSETS` | build environment | unset | Set to `1` to skip the fetch step, for example in CI jobs that do not need the feature. Without the assets, turning the feature on shows an error and nothing else breaks. |
| `VITE_MEDIAPIPE_BASE_URL` | frontend `.env` | `/mediapipe` | Base URL that holds the `wasm/` and `models/` folders. Point it at a CDN or your own bucket to avoid serving them from the site. |

## Design note: deviation from the implementation plan

The plan said "server aggregation via existing `visual_features`". That module scores per-frame
landmarks, including gaze. WP9 instead adds a separate `app/presentation` package that takes
only windowed, gaze-free aggregates. That keeps the old endpoint's contract for legacy clients
and keeps raw landmarks out of the server.
