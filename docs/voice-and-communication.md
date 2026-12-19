# Voice answers and communication metrics (WP8)

## Voice interview answers are turn-based

The interview's **Speak** mode works one answer at a time. It is not a real-time conversation:
nothing is sent until the candidate stops recording.

1. **Read aloud** (optional, off by default, remembered per browser): the question is spoken
   with the browser's built-in voice (`speechSynthesis`).
   - It runs through the `TtsProvider` interface in `frontend/src/services/tts.ts`, so a server
     TTS can be added later without UI changes.
   - Starting to record interrupts the interviewer.
2. **Record**: the microphone is requested only now. The recording uses echo cancellation and
   noise suppression, a live level meter and a 5-minute limit (`VOICE_MAX_ANSWER_SECONDS`).
3. **Transcribe**: `POST /api/v2/interviews/{id}/turns/{turn_id}/voice` (multipart `file`) runs
   the existing speech-to-text pipeline (faster-whisper or the external Whisper API) and returns
   the transcript plus delivery observations.
   - The recording is kept as a pending "take" (a `sessions` row tied to that question).
   - A new take replaces the previous unused one.
4. **Confirm**: the candidate can correct mis-heard words, then submits through the normal answer
   endpoint with `voice_session_id`.
   - The answer is stored with `input_mode = 'voice'` and `transcript_edited` (schema v9).
   - The original transcript stays with the recording.
   - Evaluation and the adaptive orchestrator treat it exactly like a typed answer.

### Errors (nothing is stored in any of these cases)

| Code | HTTP | Meaning |
|---|---|---|
| `no_speech` | 422 | No words were recognised. A transcript is never fabricated. The message hints at microphone level when the recording was very quiet. The question stays open. |
| `transcription_unavailable` | 503 | No speech-to-text provider is available. The UI offers **Type instead**. |
| `answer_too_long` | 413 | The recording exceeds `VOICE_MAX_ANSWER_SECONDS`. It is checked before transcription. |
| `turn_not_open` | 409 | The question was already answered or skipped. |

### Cleanup and privacy

- Unused takes are deleted when the question is skipped, the interview ends, or another take is
  recorded.
- Deleting an interview deletes its recordings and metrics.
- Audio files are temporary and removed after transcription. Only the transcript, word timings
  and metrics are kept.

## Communication metrics

These are delivery observations, shown separately from the content evaluation. They never feed
semantic scores.

| Metric | Notes |
|---|---|
| Pace | Words per minute overall, and while speaking (pauses excluded). No "faster is better" judgement. |
| Filler words | `contextual_v1` rules (below). |
| Pauses | Count, longest, and silence ratio. Natural pauses are not treated as a fault. |
| Transcript confidence | Mean word probability and the share of words below 0.5, when the speech model reports them. |
| Recording quality | Clipping ratio, peak/RMS level, noise floor and estimated SNR. Warnings: `clipping`, `too_quiet`, `background_noise`. Computed with PyAV + numpy, both already dependencies. |

### Filler detection (`contextual_v1`)

**Always counted:** unambiguous fillers ("um", "uh", "you know", "basically", …).

**`like`, `so` and `right`** count only where they act as fillers.

| Word | Counted as a filler | Not counted |
|---|---|---|
| `like` | Set off by a comma or pause ("it was, like, slow") | "a tool like Kafka", "I like", "looks like", "like I said" |
| `so` | Opening the answer, or a clause start followed by a comma, pause or hesitation | "so that", "so far", "and so on" |
| `right` | A tag question ("…, right?") or a stand-alone "Right, …" | "that's right", "the right index", "turn right" |

Recordings saved before WP8 report `filler_detection: "lexicon_v0"`.

### NOT ASSESSED states

`metric_states` gives each metric (`pace`, `fillers`, `pauses`, `transcript_confidence`,
`audio_quality`) a state of `assessed` or `not_assessed`, plus a reason:

| Reason | When |
|---|---|
| `no_speech` | No words were recognised. |
| `insufficient_sample` | Fewer than `VOICE_MIN_ASSESS_WORDS` (20) words or `VOICE_MIN_ASSESS_SECONDS` (10 s). Applies to pace and fillers. |
| `provider_did_not_report_confidence` | The external API returned no word probabilities. |
| `audio_not_decodable` | The recording could not be decoded for quality checks. |

The UI shows "Not assessed: <reason>" instead of a misleading number. Rule-based coaching skips
pace and filler advice for metrics that are not assessed.

Detail beyond the original columns is stored in `audio_metrics.communication_json`
(schema v9, additive).
