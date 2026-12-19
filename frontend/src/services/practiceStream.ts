/**
 * Client for the live-practice WebSocket protocol v2 (`/api/v1/ws/practice?v=2`).
 *
 * - Sends `hello` (with `resume_token` + `last_seq` after a drop) right after auth.
 * - Tracks the server's `seq` so events replayed after a reconnect are not applied twice.
 * - Gives every outgoing message an `id`; the last messages are re-sent after a reconnect and the
 *   server ignores ids it already processed (at-least-once delivery without duplicates).
 * - Pings on an interval so silence does not hit the server's idle timeout.
 * - Honours `connection.slow_down` / `connection.flow_resumed` by holding messages locally
 *   (audio is never dropped).
 * - Reconnects with backoff while the server still holds the stream (`resume_grace_seconds`).
 *
 * See docs/websocket-protocol.md.
 */
import { api } from "./api";
import type { DeliveryAlert, StreamFinalReport } from "../types";

export type StreamStatus = "connecting" | "live" | "reconnecting" | "closed";

export interface PracticeStreamConfig {
  title?: string;
  notes?: string;
  language?: string;
  save_to_database?: boolean;
}

export interface PracticeStreamHandlers {
  onStatus?: (status: StreamStatus) => void;
  onAlert?: (alert: DeliveryAlert) => void;
  onCompleted?: (report: StreamFinalReport) => void;
  /** Terminal close other than completion (idle_timeout, replaced, protocol_error, lost). */
  onClosed?: (reason: string) => void;
  onServerError?: (code: string, message: string) => void;
}

interface Envelope {
  v: number;
  seq: number | null;
  type: string;
  data: Record<string, unknown>;
}

interface Outgoing {
  id: string;
  payload: Record<string, unknown>;
}

const RESEND_WINDOW = 40;
const MAX_PENDING = 2000;
const BACKOFF_MS = [500, 1000, 2000, 4000, 8000];

export class PracticeStreamV2 {
  private ws: WebSocket | null = null;
  private resumeToken: string | null = null;
  private lastSeq = 0;
  private counter = 0;
  private sent: Outgoing[] = [];
  private pending: Outgoing[] = [];
  private throttled = false;
  private terminal = false;
  private live = false;
  private attempt = 0;
  private resumeGraceMs = 60000;
  private heartbeatMs = 15000;
  private disconnectedAt = 0;
  private pingTimer: number | null = null;
  private retryTimer: number | null = null;
  private connectResolver: ((ok: boolean) => void) | null = null;

  constructor(
    private readonly config: PracticeStreamConfig,
    private readonly handlers: PracticeStreamHandlers = {}
  ) {}

  /** Open the stream. Resolves true once the server confirmed the session, false on timeout. */
  connect(timeoutMs = 3000): Promise<boolean> {
    return new Promise((resolve) => {
      this.connectResolver = resolve;
      window.setTimeout(() => this.settleConnect(false), timeoutMs);
      this.open();
    });
  }

  get isLive(): boolean {
    return this.live && !this.terminal;
  }

  sendAudio(base64: string, elapsedSeconds: number): void {
    this.enqueue({ type: "audio.chunk", data: base64, elapsed_seconds: elapsedSeconds });
  }

  stop(): void {
    this.enqueue({ type: "session.stop" });
  }

  close(): void {
    this.terminal = true;
    this.clearTimers();
    if (this.ws) {
      this.ws.onclose = null;
      this.ws.close();
      this.ws = null;
    }
    this.setStatus("closed");
  }

  // ------------------------------------------------------------------ internals
  private settleConnect(ok: boolean): void {
    if (this.connectResolver) {
      this.connectResolver(ok);
      this.connectResolver = null;
    }
  }

  private setStatus(status: StreamStatus): void {
    this.handlers.onStatus?.(status);
  }

  private open(): void {
    const base = api.getWebSocketUrl();
    const url = `${base}${base.includes("?") ? "&" : "?"}v=2`;
    this.setStatus(this.resumeToken ? "reconnecting" : "connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(url);
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      const auth = api.getWebSocketAuthMessage();
      if (auth) {
        ws.send(auth);
      }
      const hello: Record<string, unknown> = { type: "hello", v: 2 };
      if (this.resumeToken) {
        hello.resume_token = this.resumeToken;
        hello.last_seq = this.lastSeq;
      } else {
        hello.config = this.config;
      }
      ws.send(JSON.stringify(hello));
    };
    ws.onmessage = (event) => this.onMessage(event.data);
    ws.onclose = () => this.onDrop();
    ws.onerror = () => {
      // onclose follows and handles reconnection
    };
  }

  private onMessage(raw: unknown): void {
    let msg: Envelope;
    try {
      msg = JSON.parse(String(raw)) as Envelope;
    } catch {
      return;
    }
    if (msg.type === "auth_ok" || typeof msg.v !== "number") {
      return;
    }
    if (msg.seq !== null) {
      if (msg.seq <= this.lastSeq) {
        return; // already applied before the reconnect
      }
      this.lastSeq = msg.seq;
    }
    const data = msg.data || {};
    switch (msg.type) {
      case "session.connected":
        this.resumeToken = String(data.resume_token || "");
        this.applyLimits(data);
        this.becomeLive();
        break;
      case "connection.restored":
        this.applyLimits(data);
        this.becomeLive();
        // Re-send the recent window; the server drops ids it already processed.
        this.sent.forEach((m) => this.transmit(m));
        break;
      case "connection.resume_failed":
        // The server no longer holds the stream; a fresh session.connected follows.
        this.sent = [];
        break;
      case "connection.slow_down":
        this.throttled = true;
        window.setTimeout(() => {
          this.throttled = false;
          this.flush();
        }, Number(data.retry_after_ms || 250));
        break;
      case "connection.flow_resumed":
        this.throttled = false;
        this.flush();
        break;
      case "delivery.alert":
        this.handlers.onAlert?.(data as unknown as DeliveryAlert);
        break;
      case "error":
        this.handlers.onServerError?.(String(data.code || "error"), String(data.message || ""));
        break;
      case "session.completed":
        this.terminal = true;
        this.clearTimers();
        this.handlers.onCompleted?.(data.report as StreamFinalReport);
        this.setStatus("closed");
        break;
      case "session.closed":
        this.terminal = true;
        this.clearTimers();
        this.handlers.onClosed?.(String(data.reason || "closed"));
        this.setStatus("closed");
        break;
      default:
        break;
    }
  }

  private applyLimits(data: Record<string, unknown>): void {
    const grace = Number(data.resume_grace_seconds);
    const beat = Number(data.heartbeat_seconds);
    if (Number.isFinite(grace)) this.resumeGraceMs = grace * 1000;
    if (Number.isFinite(beat) && beat > 0) this.heartbeatMs = beat * 1000;
  }

  private becomeLive(): void {
    this.live = true;
    this.attempt = 0;
    this.setStatus("live");
    this.settleConnect(true);
    this.clearTimers();
    this.pingTimer = window.setInterval(() => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ type: "ping" }));
      }
    }, Math.max(1000, this.heartbeatMs / 2));
    this.flush();
  }

  private onDrop(): void {
    this.ws = null;
    this.live = false;
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.terminal) {
      return;
    }
    if (!this.resumeToken) {
      this.terminal = true;
      this.settleConnect(false);
      this.handlers.onClosed?.("lost");
      this.setStatus("closed");
      return;
    }
    if (!this.disconnectedAt) {
      this.disconnectedAt = Date.now();
    }
    this.scheduleReconnect();
  }

  private scheduleReconnect(): void {
    if (Date.now() - this.disconnectedAt > this.resumeGraceMs) {
      this.terminal = true;
      this.handlers.onClosed?.("lost");
      this.setStatus("closed");
      return;
    }
    this.setStatus("reconnecting");
    const delay = BACKOFF_MS[Math.min(this.attempt, BACKOFF_MS.length - 1)];
    this.attempt += 1;
    this.retryTimer = window.setTimeout(() => {
      this.retryTimer = null;
      this.disconnectedAt = this.disconnectedAt || Date.now();
      this.open();
    }, delay);
  }

  private enqueue(payload: Record<string, unknown>): void {
    if (this.terminal) {
      return;
    }
    this.counter += 1;
    this.pending.push({ id: `c${this.counter}`, payload });
    if (this.pending.length > MAX_PENDING) {
      this.pending.shift();
    }
    this.flush();
  }

  private flush(): void {
    while (this.pending.length && !this.throttled && this.isLive && this.ws?.readyState === WebSocket.OPEN) {
      const next = this.pending.shift() as Outgoing;
      this.sent.push(next);
      if (this.sent.length > RESEND_WINDOW) {
        this.sent.shift();
      }
      this.transmit(next);
    }
    if (this.isLive) {
      this.disconnectedAt = 0;
    }
  }

  private transmit(message: Outgoing): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ ...message.payload, id: message.id }));
    }
  }

  private clearTimers(): void {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.retryTimer) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
  }
}
