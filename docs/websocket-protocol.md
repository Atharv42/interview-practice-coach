# Live-practice WebSocket protocol

Endpoint: `/api/v1/ws/practice[/{session_id}]`. Used by the Practice Studio for live delivery
alerts while recording. Interview voice answers do **not** use the WebSocket; they are
turn-based uploads (see [voice-and-communication.md](voice-and-communication.md)).

| Version | Select with | Status |
|---|---|---|
| v1 | no `v` parameter | Unchanged and still supported (`stream_start`, `audio_chunk`, `stream_stop`, …). |
| v2 | `?v=2` | Used by the frontend since WP8. Described below. |

## Authentication

Unchanged from v1. With `?auth=message` the first frame must be `{"type": "auth", "token": "…"}`;
the server answers `{"type": "auth_ok"}`. Tokens never go in the URL. A stream can only be resumed
by the account that created it.

## Handshake

After auth the client must send `hello` within 10 s:

```json
{"type": "hello", "v": 2, "config": {"title": "…", "language": "en", "save_to_database": true}}
```

To resume after a dropped connection:

```json
{"type": "hello", "v": 2, "resume_token": "…", "last_seq": 17}
```

A missing or invalid `hello`, or an unsupported `v`, ends with
`session.closed {reason: "protocol_error", code}` and close code 4400.

## Server envelope

Every server message (after `auth_ok`) is:

```json
{"v": 2, "seq": 18, "type": "metrics.update", "data": {…}}
```

- **Session events** carry an increasing `seq` and are kept in a replay buffer
  (`WS_REPLAY_BUFFER`, default 200).
- **Connection control** messages carry `seq: null` and are never replayed.

| type | seq | data |
|---|---|---|
| `session.connected` | yes | `session_id`, `resume_token`, `heartbeat_seconds`, `idle_timeout_seconds`, `resume_grace_seconds`, `max_queue`, `replay_buffer` |
| `session.configured` | yes | `session_id` (reply to `session.configure`) |
| `metrics.update` | yes | live metrics (reply to `visual.frame`) |
| `delivery.alert` | yes | `alert_type`, `message`, `severity`, `timestamp_seconds` |
| `error` | yes | `code`, `message`, `ref` (the client message `id`) |
| `session.completed` | yes | `report`. **Terminal.** |
| `session.closed` | yes (idle) / null | `reason`: `idle_timeout`, `replaced`, `protocol_error`. **Terminal.** |
| `connection.heartbeat` | null | `server_time` |
| `connection.restored` | null | `session_id`, `replayed`, `replay_complete`, `last_seq`, limits |
| `connection.resume_failed` | null | `reason`. A fresh `session.connected` follows. |
| `connection.slow_down` | null | `queue_depth`, `max_queue`, `retry_after_ms` |
| `connection.flow_resumed` | null | `queue_depth` |
| `pong` | null | `ref` |

No message follows a terminal one.

## Client messages

Every message is validated against its schema. Unknown fields are rejected with
`error {code: "invalid_message"}`; unknown types get `error {code: "unknown_type"}`.

A client message may carry an `id` (up to 64 characters). The server processes each `id` once
per stream: re-sending after a reconnect is safe.

| type | fields |
|---|---|
| `session.configure` | `config`. Allowed only before any audio is sent. |
| `audio.chunk` | `data` (base64), `elapsed_seconds`. Binary frames are also accepted as audio. |
| `visual.frame` | `frame` |
| `silence.check` | `elapsed_seconds` |
| `ping` | — |
| `session.stop` | — (finalises the recording and returns `session.completed`) |

## Heartbeat and idle timeout

- The server sends `connection.heartbeat` every `WS_HEARTBEAT_SECONDS` (default 15).
- If no client message arrives for `WS_IDLE_TIMEOUT_SECONDS` (default 90), the server sends
  `session.closed {reason: "idle_timeout"}` and closes with 4408. The recording is saved if it
  has content.
- Clients should `ping` about every half heartbeat while idle.

## Reconnection

1. When a connection drops without a terminal message, the stream is **parked** for
   `WS_RESUME_GRACE_SECONDS` (default 60).
2. The client reconnects and sends `hello` with `resume_token` and the last `seq` it applied.
3. The server replays the buffered events after that `seq`, then sends `connection.restored`.
   `replay_complete: false` means some events had already left the buffer.
4. The client re-sends its recent messages. Their `id`s make the resend idempotent.

If the old socket is still open (half-open network), the new connection takes over and the old one
receives `session.closed {reason: "replaced"}` (close code 4409).

A parked stream that is not resumed in time is finalised and saved only if it has content.
State is in-process: parked streams do not survive a server restart (they are finalised on a
normal shutdown).

## Backpressure

Client messages pass through a bounded queue (`WS_QUEUE_SIZE`, default 64).

- When the queue is 3/4 full, the server sends `connection.slow_down`.
- When it drains to 1/4, the server sends `connection.flow_resumed`.
- A full queue makes the server stop reading, so TCP flow control holds the sender back.
  Nothing is dropped.

The frontend client (`frontend/src/services/practiceStream.ts`) holds audio locally while
throttled or reconnecting.
