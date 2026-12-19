"""WebSocket protocol v2 for live practice streams (``/api/v1/ws/practice?v=2``).

v1 (no ``v`` parameter) is unchanged. v2 adds, per docs/websocket-protocol.md:

- an envelope on every server message: ``{"v": 2, "seq": n | null, "type": ..., "data": {...}}``.
  Session events are numbered (``seq``) and kept in a bounded replay buffer; connection control
  messages (heartbeat, flow control, pong) carry ``seq: null`` and are never replayed;
- a ``hello`` handshake, validated message schemas and idempotent processing of client
  messages that carry an ``id``;
- a server heartbeat and an idle timeout;
- reconnection: ``session.connected`` returns a ``resume_token``. After a disconnect the stream
  is parked for ``WS_RESUME_GRACE_SECONDS``; a new connection that sends
  ``hello {resume_token, last_seq}`` gets the missed events replayed and continues the same
  recording. A parked stream that is not resumed is finalised (saved only if it has content);
- backpressure: client messages go through a bounded queue. Above 3/4 full the server sends
  ``connection.slow_down``; below 1/4 it sends ``connection.flow_resumed``. When the queue is
  full the server stops reading, so TCP flow control holds the client back; nothing is dropped;
- terminal states: ``session.completed`` (after ``session.stop``) and ``session.closed`` with a
  reason (``idle_timeout``, ``replaced``, ``protocol_error``). No message follows a terminal one.

All state is in-process (one Render instance). Parked streams do not survive a restart.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.config import load_settings
from app.models.streaming import StreamStartConfig
from app.models.visual import VisualFrameSample
from app.pipeline.streaming_session import StreamingSession
from app.storage.session_repository import SessionRepository

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 2
HELLO_TIMEOUT_SECONDS = 10.0
MAX_PARKED_STREAMS = 100
MAX_SEEN_CLIENT_IDS = 512
CLOSE_IDLE = 4408
CLOSE_PROTOCOL = 4400
CLOSE_REPLACED = 4409


# ---------------------------------------------------------------------- client message schemas
class _ClientMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    id: str | None = Field(default=None, max_length=64)


class HelloMessage(_ClientMessage):
    type: Literal["hello"]
    v: int
    resume_token: str | None = Field(default=None, max_length=128)
    last_seq: int = Field(default=0, ge=0)
    config: dict[str, Any] | None = None


class ConfigureMessage(_ClientMessage):
    type: Literal["session.configure"]
    config: dict[str, Any]


class AudioChunkMessage(_ClientMessage):
    type: Literal["audio.chunk"]
    data: str = Field(..., min_length=1)
    elapsed_seconds: float | None = Field(default=None, ge=0.0)


class VisualFrameMessage(_ClientMessage):
    type: Literal["visual.frame"]
    frame: dict[str, Any]


class SilenceCheckMessage(_ClientMessage):
    type: Literal["silence.check"]
    elapsed_seconds: float = Field(..., ge=0.0)


class SimpleMessage(_ClientMessage):
    type: Literal["ping", "session.stop"]


CLIENT_MESSAGES: dict[str, type[_ClientMessage]] = {
    "session.configure": ConfigureMessage,
    "audio.chunk": AudioChunkMessage,
    "visual.frame": VisualFrameMessage,
    "silence.check": SilenceCheckMessage,
    "ping": SimpleMessage,
    "session.stop": SimpleMessage,
}


# ---------------------------------------------------------------------- stream state
@dataclass
class Outbox:
    """Numbers session events and keeps the latest ones for replay after a reconnect."""

    capacity: int
    seq: int = 0
    buffer: deque = field(default_factory=deque)

    def make(self, msg_type: str, data: dict[str, Any], sequenced: bool = True) -> dict:
        envelope: dict[str, Any] = {"v": PROTOCOL_VERSION, "seq": None, "type": msg_type}
        if sequenced:
            self.seq += 1
            envelope["seq"] = self.seq
            self.buffer.append(envelope | {"data": data})
            while len(self.buffer) > self.capacity:
                self.buffer.popleft()
        envelope["data"] = data
        return envelope

    def since(self, last_seq: int) -> tuple[list[dict], bool]:
        """Events after ``last_seq`` and whether the buffer still held all of them."""
        events = [e for e in self.buffer if e["seq"] > last_seq]
        complete = last_seq >= self.seq or (bool(events) and events[0]["seq"] == last_seq + 1)
        return events, complete


@dataclass
class StreamState:
    token: str
    owner_id: str
    session: StreamingSession
    outbox: Outbox
    seen_ids: OrderedDict = field(default_factory=OrderedDict)
    audio_started: bool = False
    replaced: asyncio.Event = field(default_factory=asyncio.Event)
    attached: bool = True
    expiry_task: asyncio.Task | None = None

    def first_time(self, client_id: str | None) -> bool:
        """Idempotency: False when a client message id was already processed."""
        if client_id is None:
            return True
        if client_id in self.seen_ids:
            return False
        self.seen_ids[client_id] = True
        while len(self.seen_ids) > MAX_SEEN_CLIENT_IDS:
            self.seen_ids.popitem(last=False)
        return True


class StreamRegistry:
    """Live and parked v2 streams by resume token (bounded)."""

    def __init__(self) -> None:
        self._streams: dict[str, StreamState] = {}

    def __len__(self) -> int:
        return len(self._streams)

    def add(self, state: StreamState) -> None:
        self._streams[state.token] = state

    def get(self, token: str | None, owner_id: str) -> StreamState | None:
        state = self._streams.get(token or "")
        if state is None or not secrets.compare_digest(state.owner_id, owner_id):
            return None
        return state

    def remove(self, token: str) -> None:
        state = self._streams.pop(token, None)
        if state is not None and state.expiry_task is not None:
            state.expiry_task.cancel()

    def park(self, state: StreamState, grace: float) -> None:
        state.attached = False
        parked = [s for s in self._streams.values() if not s.attached]
        if len(parked) > MAX_PARKED_STREAMS:  # bound memory: finalise the oldest parked
            oldest = parked[0]
            self.remove(oldest.token)
            asyncio.create_task(_finalize_quietly(oldest))
        state.expiry_task = asyncio.create_task(self._expire(state, grace))

    async def _expire(self, state: StreamState, grace: float) -> None:
        await asyncio.sleep(grace)
        if self._streams.get(state.token) is state and not state.attached:
            self._streams.pop(state.token, None)
            await _finalize_quietly(state)

    async def finalize_all(self) -> None:
        """Finalise parked streams (application shutdown)."""
        for state in list(self._streams.values()):
            self.remove(state.token)
            if not state.attached:
                await _finalize_quietly(state)


registry = StreamRegistry()


async def _finalize_quietly(state: StreamState) -> None:
    try:
        await run_in_threadpool(state.session.finalize, False)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Finalising parked v2 stream failed: %s", exc)


# ---------------------------------------------------------------------- connection handler
class _Connection:
    def __init__(self, websocket: WebSocket, state: StreamState) -> None:
        self.ws = websocket
        self.state = state
        self.lock = asyncio.Lock()
        self.alive = True
        self.last_activity = time.monotonic()

    async def emit(self, msg_type: str, data: dict[str, Any], sequenced: bool = True) -> None:
        envelope = self.state.outbox.make(msg_type, data, sequenced)
        await self.send_raw(envelope)

    async def send_raw(self, envelope: dict[str, Any]) -> None:
        if not self.alive:
            return
        async with self.lock:
            try:
                await self.ws.send_json(envelope)
            except Exception:
                self.alive = False


async def _close(websocket: WebSocket, code: int, reason: str = "") -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except Exception:
        pass


async def _receive_hello(websocket: WebSocket) -> HelloMessage | str:
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=HELLO_TIMEOUT_SECONDS)
        hello = HelloMessage.model_validate(json.loads(raw))
    except TimeoutError:
        return "hello_timeout"
    except (json.JSONDecodeError, ValidationError, KeyError, RuntimeError, WebSocketDisconnect):
        return "hello_required"
    if hello.v != PROTOCOL_VERSION:
        return "unsupported_version"
    return hello


def _stream_config(raw: dict[str, Any] | None, session_id: str | None) -> StreamStartConfig:
    cfg = dict(raw or {})
    if session_id and "session_id" not in cfg:
        cfg["session_id"] = session_id
    return StreamStartConfig(**cfg)


async def run_v2(
    websocket: WebSocket,
    owner_id: str,
    session_id: str | None,
    repo: SessionRepository,
) -> None:
    """Serve one v2 connection (the socket is accepted and authenticated)."""
    settings = load_settings()
    hello = await _receive_hello(websocket)
    if isinstance(hello, str):
        await websocket.send_json(
            {
                "v": PROTOCOL_VERSION,
                "seq": None,
                "type": "session.closed",
                "data": {"reason": "protocol_error", "code": hello},
            }
        )
        await _close(websocket, CLOSE_PROTOCOL, hello)
        return

    state: StreamState | None = None
    resume_failed: str | None = None
    if hello.resume_token:
        state = registry.get(hello.resume_token, owner_id)
        if state is None:
            resume_failed = "unknown_or_expired"
        else:
            if state.expiry_task is not None:
                state.expiry_task.cancel()
                state.expiry_task = None
            if state.attached:  # the old socket is still open (half-open network): take over
                state.replaced.set()
                await asyncio.sleep(0)
            state.replaced = asyncio.Event()
            state.attached = True

    if state is None:
        try:
            config = _stream_config(hello.config, session_id)
        except (ValidationError, TypeError):
            await websocket.send_json(
                {
                    "v": PROTOCOL_VERSION,
                    "seq": None,
                    "type": "session.closed",
                    "data": {"reason": "protocol_error", "code": "invalid_config"},
                }
            )
            await _close(websocket, CLOSE_PROTOCOL, "invalid_config")
            return
        state = StreamState(
            token=secrets.token_urlsafe(24),
            owner_id=owner_id,
            session=StreamingSession(config=config, repository=repo, owner_id=owner_id),
            outbox=Outbox(capacity=settings.ws_replay_buffer),
        )
        registry.add(state)

    conn = _Connection(websocket, state)
    limits = {
        "heartbeat_seconds": settings.ws_heartbeat_seconds,
        "idle_timeout_seconds": settings.ws_idle_timeout_seconds,
        "resume_grace_seconds": settings.ws_resume_grace_seconds,
        "max_queue": settings.ws_queue_size,
        "replay_buffer": settings.ws_replay_buffer,
    }
    if resume_failed:
        await conn.emit("connection.resume_failed", {"reason": resume_failed}, sequenced=False)
    if hello.resume_token and not resume_failed:
        events, complete = state.outbox.since(hello.last_seq)
        for envelope in events:
            await conn.send_raw(envelope)
        await conn.emit(
            "connection.restored",
            {
                "session_id": state.session.session_id,
                "replayed": len(events),
                "replay_complete": complete,
                "last_seq": state.outbox.seq,
                **limits,
            },
            sequenced=False,
        )
    else:
        await conn.emit(
            "session.connected",
            {
                "session_id": state.session.session_id,
                "resume_token": state.token,
                "protocol": PROTOCOL_VERSION,
                **limits,
            },
        )

    outcome = await _serve(conn, settings)
    if outcome == "disconnected":
        if settings.ws_resume_grace_seconds > 0:
            registry.park(state, settings.ws_resume_grace_seconds)
        else:
            registry.remove(state.token)
            await _finalize_quietly(state)
    elif outcome == "replaced":
        await conn.emit("session.closed", {"reason": "replaced"}, sequenced=False)
        await _close(websocket, CLOSE_REPLACED, "replaced")
    elif outcome == "idle_timeout":
        registry.remove(state.token)
        await conn.emit("session.closed", {"reason": "idle_timeout"})
        await _close(websocket, CLOSE_IDLE, "idle_timeout")
        await _finalize_quietly(state)
    else:  # completed: session.completed was sent by the worker
        registry.remove(state.token)
        await _close(websocket, status.WS_1000_NORMAL_CLOSURE)


async def _serve(conn: _Connection, settings) -> str:
    queue: asyncio.Queue = asyncio.Queue(maxsize=settings.ws_queue_size)
    high = max(1, (settings.ws_queue_size * 3) // 4)
    low = settings.ws_queue_size // 4
    flow = {"throttled": False}

    async def reader() -> str:
        try:
            while True:
                message = await conn.ws.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                conn.last_activity = time.monotonic()
                await queue.put(message)  # blocks when full: TCP backpressure
                if not flow["throttled"] and queue.qsize() >= high:
                    flow["throttled"] = True
                    await conn.emit(
                        "connection.slow_down",
                        {
                            "queue_depth": queue.qsize(),
                            "max_queue": settings.ws_queue_size,
                            "retry_after_ms": 250,
                        },
                        sequenced=False,
                    )
        except (WebSocketDisconnect, RuntimeError):
            pass
        conn.alive = False
        await queue.put(None)
        return "disconnected"

    async def worker() -> str:
        while True:
            message = await queue.get()
            if message is None:
                return "disconnected"
            if flow["throttled"] and queue.qsize() <= low:
                flow["throttled"] = False
                await conn.emit(
                    "connection.flow_resumed", {"queue_depth": queue.qsize()}, sequenced=False
                )
            if await _handle(conn, message):
                return "completed"

    async def heartbeat() -> str:
        while True:
            await asyncio.sleep(
                min(settings.ws_heartbeat_seconds, settings.ws_idle_timeout_seconds)
            )
            if time.monotonic() - conn.last_activity >= settings.ws_idle_timeout_seconds:
                return "idle_timeout"
            await conn.emit("connection.heartbeat", {"server_time": time.time()}, sequenced=False)

    async def replaced() -> str:
        await conn.state.replaced.wait()
        return "replaced"

    tasks = {
        asyncio.create_task(reader()): "reader",
        asyncio.create_task(worker()): "worker",
        asyncio.create_task(heartbeat()): "heartbeat",
        asyncio.create_task(replaced()): "replaced",
    }
    try:
        while True:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finished = {tasks[t]: t for t in done}
            if "worker" in finished:  # completed, or drained after a disconnect
                return finished["worker"].result()
            if "heartbeat" in finished or "replaced" in finished:
                return (finished.get("heartbeat") or finished["replaced"]).result()
            # reader finished (disconnect): keep waiting for the worker to drain the queue
            tasks.pop(finished["reader"], None)
    finally:
        for task in tasks:
            task.cancel()


async def _error(conn: _Connection, code: str, message: str, ref: str | None = None) -> None:
    await conn.emit("error", {"code": code, "message": message, "ref": ref})


async def _handle(conn: _Connection, message: dict[str, Any]) -> bool:
    """Process one client message. Returns True when the session reached completion."""
    state = conn.state
    session = state.session
    if message.get("bytes"):
        state.audio_started = True
        try:
            alerts = session.process_audio_chunk(message["bytes"])
        except ValueError as exc:
            await _error(conn, "audio_limit", str(exc))
            return False
        for alert in alerts:
            await conn.emit("delivery.alert", alert.model_dump())
        return False

    text = message.get("text")
    if not text:
        return False
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        await _error(conn, "malformed_json", "Message is not valid JSON.")
        return False
    if not isinstance(raw, dict):
        await _error(conn, "invalid_message", "Message must be a JSON object.")
        return False
    msg_type = raw.get("type")
    schema = CLIENT_MESSAGES.get(str(msg_type))
    ref = raw.get("id") if isinstance(raw.get("id"), str) else None
    if schema is None:
        await _error(conn, "unknown_type", f"Unrecognised message type '{msg_type}'.", ref)
        return False
    try:
        msg = schema.model_validate(raw)
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors()[:3])
        await _error(conn, "invalid_message", f"Invalid '{msg_type}' message ({fields}).", ref)
        return False

    if msg.type == "ping":
        await conn.emit("pong", {"ref": msg.id}, sequenced=False)
        return False
    if not state.first_time(msg.id):
        return False  # duplicate delivery after a reconnect: already processed

    if isinstance(msg, ConfigureMessage):
        if state.audio_started:
            await _error(conn, "already_started", "Configure before sending audio.", ref)
            return False
        try:
            config = _stream_config(msg.config, session.session_id)
        except (ValidationError, TypeError):
            await _error(conn, "invalid_config", "Invalid session configuration.", ref)
            return False
        state.session = StreamingSession(
            config=config, repository=session.repository, owner_id=state.owner_id
        )
        await conn.emit("session.configured", {"session_id": state.session.session_id})
    elif isinstance(msg, AudioChunkMessage):
        try:
            chunk = base64.b64decode(msg.data, validate=True)
        except (binascii.Error, ValueError):
            await _error(conn, "invalid_audio", "Invalid base64 audio chunk.", ref)
            return False
        state.audio_started = True
        try:
            alerts = session.process_audio_chunk(chunk, msg.elapsed_seconds)
        except ValueError as exc:
            await _error(conn, "audio_limit", str(exc), ref)
            return False
        for alert in alerts:
            await conn.emit("delivery.alert", alert.model_dump())
    elif isinstance(msg, VisualFrameMessage):
        try:
            frame = VisualFrameSample(**msg.frame)
        except (ValidationError, TypeError):
            await _error(conn, "invalid_frame", "Invalid visual frame.", ref)
            return False
        update, alerts = session.process_visual_frame(frame)
        await conn.emit("metrics.update", update.model_dump())
        for alert in alerts:
            await conn.emit("delivery.alert", alert.model_dump())
    elif isinstance(msg, SilenceCheckMessage):
        for alert in session.process_silence_interval(msg.elapsed_seconds):
            await conn.emit("delivery.alert", alert.model_dump())
    elif msg.type == "session.stop":
        report = await run_in_threadpool(session.finalize, True)
        await conn.emit("session.completed", {"report": report.model_dump()})
        return True
    return False
