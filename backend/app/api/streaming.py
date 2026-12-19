"""WebSocket API endpoints for real-time practice audio, visual frames, and live alerts."""

import asyncio
import base64
import binascii
import json
import logging

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, status
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.api.sessions import get_session_repo
from app.api.ws_v2 import run_v2
from app.models.streaming import (
    ClientMessageType,
    ServerMessageType,
    StreamStartConfig,
)
from app.models.visual import VisualFrameSample
from app.pipeline.streaming_session import StreamingSession
from app.security import (
    WS_AUTH_TIMEOUT_SECONDS,
    WS_REQUIRED_MESSAGE,
    resolve_websocket_message_token,
    verify_websocket_access,
    websocket_wants_message_auth,
)
from app.storage.session_repository import SessionRepository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ws", tags=["Real-Time Streaming"])


async def _await_message_auth(websocket: WebSocket) -> str | None:
    """Wait for a first-frame ``{"type": "auth", "token": ...}`` message and resolve it."""
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=WS_AUTH_TIMEOUT_SECONDS)
        data = json.loads(raw)
    except (TimeoutError, json.JSONDecodeError, WebSocketDisconnect, RuntimeError, KeyError):
        return None
    if not isinstance(data, dict) or data.get("type") != "auth":
        return None
    owner = await run_in_threadpool(resolve_websocket_message_token, data.get("token"))
    if owner:
        await websocket.send_json({"type": "auth_ok"})
    return owner


@router.websocket("/practice")
@router.websocket("/practice/{session_id}")
async def practice_streaming_endpoint(
    websocket: WebSocket,
    session_id: str | None = None,
    repo: SessionRepository = Depends(get_session_repo),
) -> None:
    """Handle bidirectional real-time delivery mechanics streaming.

    ``?v=2`` selects protocol v2 (envelopes, heartbeat, resume, backpressure; see
    app/api/ws_v2.py and docs/websocket-protocol.md). Without it the v1 protocol below is used.

    Accepts live audio chunks and geometric visual landmark frames. Emits live
    pacing updates and delivery alerts. Consolidates final report when stream ends.
    """
    allowed, reason, owner_id = verify_websocket_access(websocket)
    # ?auth=message: credentials arrive in the first frame instead of the URL. Used both when
    # the handshake carried no credentials (auth required) and in open dev mode ("local"),
    # so a signed-in developer still gets their own workspace.
    deferred_auth = websocket_wants_message_auth(websocket) and (
        (not allowed and reason == WS_REQUIRED_MESSAGE) or (allowed and owner_id == "local")
    )
    if not allowed and not deferred_auth:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=reason)
        return

    await websocket.accept()

    if deferred_auth:
        fallback_owner = owner_id if allowed else ""
        owner_id = await _await_message_auth(websocket) or fallback_owner
        if not owner_id:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=WS_REQUIRED_MESSAGE)
            return

    if websocket.query_params.get("v") == "2":
        await run_v2(websocket, owner_id, session_id, repo)
        return

    active_session: StreamingSession | None = None

    try:
        # Default starting configuration if not explicitly provided
        active_session = StreamingSession(
            config=StreamStartConfig(session_id=session_id),
            repository=repo,
            owner_id=owner_id,
        )

        # Notify client connection is ready
        await websocket.send_json(
            {
                "type": ServerMessageType.READY,
                "session_id": active_session.session_id,
                "message": "Real-time streaming pipeline initialized and ready.",
            }
        )

        while True:
            # Handle both text (JSON) and binary (direct audio bytes) frames
            message = await websocket.receive()

            if "bytes" in message and message["bytes"]:
                raw_bytes = message["bytes"]
                try:
                    alerts = active_session.process_audio_chunk(raw_bytes)
                except ValueError as exc:
                    await websocket.send_json(
                        {"type": ServerMessageType.ERROR, "message": str(exc)}
                    )
                    continue
                for alert in alerts:
                    await websocket.send_json(
                        {"type": ServerMessageType.ALERT, "alert": alert.model_dump()}
                    )
                continue

            if "text" not in message or not message["text"]:
                continue

            text_payload = message["text"]
            try:
                data = json.loads(text_payload)
            except json.JSONDecodeError:
                await websocket.send_json(
                    {
                        "type": ServerMessageType.ERROR,
                        "message": "Malformed JSON payload received.",
                    }
                )
                continue

            if not isinstance(data, dict):
                await websocket.send_json(
                    {
                        "type": ServerMessageType.ERROR,
                        "message": "WebSocket payload must be a JSON object.",
                    }
                )
                continue

            msg_type = data.get("type")

            # 1. Custom initialization
            if msg_type == ClientMessageType.START:
                raw_cfg = data.get("config", {})
                if not isinstance(raw_cfg, dict):
                    await websocket.send_json(
                        {"type": ServerMessageType.ERROR, "message": "Invalid stream_start config."}
                    )
                    continue
                if session_id and "session_id" not in raw_cfg:
                    raw_cfg["session_id"] = session_id
                try:
                    cfg = StreamStartConfig(**raw_cfg)
                except ValidationError:
                    await websocket.send_json(
                        {
                            "type": ServerMessageType.ERROR,
                            "message": "Invalid stream_start parameters.",
                        }
                    )
                    continue
                active_session = StreamingSession(
                    config=cfg,
                    repository=repo,
                    owner_id=owner_id,
                )
                await websocket.send_json(
                    {
                        "type": ServerMessageType.READY,
                        "session_id": active_session.session_id,
                        "message": "Stream configured.",
                    }
                )

            # 2. Audio chunk (base64 encoded)
            elif msg_type == ClientMessageType.AUDIO_CHUNK:
                b64_data = data.get("data", "")
                if b64_data:
                    try:
                        raw_audio = base64.b64decode(b64_data, validate=True)
                    except (binascii.Error, ValueError):
                        await websocket.send_json(
                            {
                                "type": ServerMessageType.ERROR,
                                "message": "Invalid base64 audio chunk.",
                            }
                        )
                        continue
                    elapsed = data.get("elapsed_seconds")
                    try:
                        alerts = active_session.process_audio_chunk(raw_audio, elapsed)
                    except ValueError as exc:
                        await websocket.send_json(
                            {"type": ServerMessageType.ERROR, "message": str(exc)}
                        )
                        continue
                    for alert in alerts:
                        await websocket.send_json(
                            {"type": ServerMessageType.ALERT, "alert": alert.model_dump()}
                        )

            # 3. Client-side visual landmark frame
            elif msg_type == ClientMessageType.VISUAL_FRAME:
                raw_frame = data.get("frame", {})
                try:
                    frame = VisualFrameSample(**raw_frame)
                except (ValidationError, TypeError):
                    await websocket.send_json(
                        {
                            "type": ServerMessageType.ERROR,
                            "message": "Invalid visual_frame payload.",
                        }
                    )
                    continue
                update, alerts = active_session.process_visual_frame(frame)

                # Send running metrics update
                await websocket.send_json(
                    {
                        "type": ServerMessageType.METRICS_UPDATE,
                        "update": update.model_dump(),
                    }
                )

                # Send any triggered alerts
                for alert in alerts:
                    await websocket.send_json(
                        {"type": ServerMessageType.ALERT, "alert": alert.model_dump()}
                    )

            # 4. Check silence / pause
            elif msg_type == "silence_check":
                elapsed = data.get("elapsed_seconds", active_session.get_elapsed_seconds())
                try:
                    elapsed_val = float(elapsed)
                except (TypeError, ValueError):
                    await websocket.send_json(
                        {
                            "type": ServerMessageType.ERROR,
                            "message": "Invalid elapsed_seconds value.",
                        }
                    )
                    continue
                alerts = active_session.process_silence_interval(elapsed_val)
                for alert in alerts:
                    await websocket.send_json(
                        {"type": ServerMessageType.ALERT, "alert": alert.model_dump()}
                    )

            # Late/duplicate auth frame (already authenticated at handshake): acknowledge only
            elif msg_type == "auth":
                await websocket.send_json({"type": "auth_ok"})

            # 5. Heartbeat Ping
            elif msg_type == ClientMessageType.PING:
                await websocket.send_json({"type": ServerMessageType.PONG})

            # 6. Stream completion
            elif msg_type == ClientMessageType.STOP:
                report = await run_in_threadpool(active_session.finalize, True)
                await websocket.send_json(
                    {
                        "type": ServerMessageType.FINAL_REPORT,
                        "report": report.model_dump(),
                    }
                )
                break

            else:
                await websocket.send_json(
                    {
                        "type": ServerMessageType.ERROR,
                        "message": f"Unrecognized message type '{msg_type}'.",
                    }
                )

    except WebSocketDisconnect:
        # Graceful disconnect: only persist if actual audio or visual content was captured
        if active_session:
            try:
                await run_in_threadpool(active_session.finalize, False)
            except Exception as exc:
                logger.warning("Error finalizing disconnected session: %s", exc)
    except Exception as exc:
        logger.exception("Unexpected error in WebSocket session: %s", exc)
        try:
            await websocket.send_json(
                {
                    "type": ServerMessageType.ERROR,
                    "message": "Internal server processing error.",
                }
            )
        except Exception:
            pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass
