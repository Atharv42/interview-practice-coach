import React, { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, ArrowRight, Keyboard, Loader2, Mic, RotateCcw, Square } from "lucide-react";
import { ApiError, api } from "../services/api";
import { VoiceTranscription } from "../types";
import { AudioMeter } from "./AudioMeter";
import { CommunicationPanel } from "./CommunicationPanel";

const MAX_RECORD_SECONDS = 300;
const MAX_ANSWER_CHARS = 8000;

type Phase = "idle" | "requesting" | "recording" | "transcribing" | "review";

interface VoiceAnswerProps {
  interviewId: string;
  turnId: string;
  busy: boolean;
  /** Called when recording starts, e.g. to stop the interviewer speaking (interruption). */
  onRecordingStart?: () => void;
  onSubmit: (text: string, voiceSessionId: string) => void;
  onSwitchToText: () => void;
}

function pickMimeType(): string {
  const options = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
  return options.find((t) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(t)) ?? "";
}

/**
 * Turn-based voice answer: record → transcribe with the existing speech pipeline → the candidate
 * checks (and may correct) the transcript → it is submitted like a typed answer. This is not a
 * real-time conversation: nothing is sent until the candidate stops recording.
 */
export const VoiceAnswer: React.FC<VoiceAnswerProps> = ({
  interviewId,
  turnId,
  busy,
  onRecordingStart,
  onSubmit,
  onSwitchToText,
}) => {
  const [phase, setPhase] = useState<Phase>("idle");
  const [seconds, setSeconds] = useState(0);
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [take, setTake] = useState<VoiceTranscription | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState<{ message: string; code: string | null } | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<number | null>(null);

  const releaseMic = useCallback(() => {
    if (timerRef.current) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    setStream((current) => {
      current?.getTracks().forEach((t) => t.stop());
      return null;
    });
  }, []);

  // A new question resets the recorder; leaving the page releases the microphone.
  useEffect(() => {
    setPhase("idle");
    setTake(null);
    setText("");
    setError(null);
  }, [turnId]);
  useEffect(() => releaseMic, [releaseMic]);

  const upload = async (blob: Blob, mimeType: string) => {
    setPhase("transcribing");
    try {
      const ext = mimeType.includes("ogg") ? "ogg" : mimeType.includes("mp4") ? "m4a" : "webm";
      const result = await api.transcribeVoiceAnswer(interviewId, turnId, blob, `answer.${ext}`);
      setTake(result);
      setText(result.transcript);
      setPhase("review");
    } catch (err) {
      const code = err instanceof ApiError ? err.code : null;
      setError({ message: err instanceof Error ? err.message : "Transcription failed.", code });
      setPhase("idle");
    }
  };

  const start = async () => {
    setError(null);
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setError({ message: "Voice answers need a secure (https) page and a browser with microphone support.", code: "unsupported" });
      return;
    }
    setPhase("requesting");
    let media: MediaStream;
    try {
      media = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch {
      setError({
        message: "Microphone access was blocked. Allow it in the browser's site settings, or type your answer.",
        code: "permission_denied",
      });
      setPhase("idle");
      return;
    }
    const mimeType = pickMimeType();
    const recorder = mimeType ? new MediaRecorder(media, { mimeType }) : new MediaRecorder(media);
    chunksRef.current = [];
    recorder.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) chunksRef.current.push(e.data);
    };
    recorder.onstop = () => {
      const type = recorder.mimeType || mimeType || "audio/webm";
      const blob = new Blob(chunksRef.current, { type });
      releaseMic();
      if (blob.size < 1000) {
        setError({ message: "The recording was empty. Record again and speak for a few seconds.", code: "no_speech" });
        setPhase("idle");
        return;
      }
      void upload(blob, type);
    };
    recorderRef.current = recorder;
    setStream(media);
    setSeconds(0);
    onRecordingStart?.();
    recorder.start(1000);
    setPhase("recording");
    timerRef.current = window.setInterval(() => {
      setSeconds((s) => {
        if (s + 1 >= MAX_RECORD_SECONDS && recorder.state === "recording") recorder.stop();
        return s + 1;
      });
    }, 1000);
  };

  const stop = () => {
    if (recorderRef.current && recorderRef.current.state === "recording") {
      recorderRef.current.stop();
    }
  };

  const recordAgain = () => {
    setTake(null);
    setText("");
    setPhase("idle");
  };

  const mmss = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

  return (
    <div className="voice-answer">
      {error && (
        <div className="alert-error">
          <AlertCircle size={16} /> {error.message}
          {error.code === "transcription_unavailable" && (
            <button type="button" className="btn-secondary btn-sm" onClick={onSwitchToText}>
              <Keyboard size={14} /> Type instead
            </button>
          )}
        </div>
      )}

      {(phase === "idle" || phase === "requesting") && (
        <div className="voice-controls">
          <button type="button" className="btn-primary" disabled={busy || phase === "requesting"} onClick={() => void start()}>
            {phase === "requesting" ? <Loader2 size={16} className="spinner" /> : <Mic size={16} />} Record answer
          </button>
          <span className="text-muted">
            Turn-based: speak your full answer, then stop. You can check the transcript before sending. Limit{" "}
            {MAX_RECORD_SECONDS / 60} minutes.
          </span>
        </div>
      )}

      {phase === "recording" && (
        <div className="voice-controls voice-recording">
          <span className="voice-dot" aria-hidden="true" />
          <span className="voice-timer" aria-live="polite">Recording {mmss}</span>
          <div className="voice-meter">
            <AudioMeter stream={stream} isRecording />
          </div>
          <button type="button" className="btn-primary" onClick={stop}>
            <Square size={16} /> Stop
          </button>
        </div>
      )}

      {phase === "transcribing" && (
        <div className="voice-controls">
          <Loader2 size={16} className="spinner" /> Transcribing your answer…
        </div>
      )}

      {phase === "review" && take && (
        <div className="voice-review">
          <label className="form-label" htmlFor={`voice-text-${turnId}`}>
            Transcript: correct any words the transcription got wrong, then submit
          </label>
          <textarea
            id={`voice-text-${turnId}`}
            className="form-textarea interview-answer"
            rows={6}
            maxLength={MAX_ANSWER_CHARS}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <CommunicationPanel metrics={take.communication} />
          <div className="interview-actions">
            <span className="text-muted">{take.duration_seconds.toFixed(0)}s recorded</span>
            <button type="button" className="btn-secondary" disabled={busy} onClick={recordAgain}>
              <RotateCcw size={16} /> Record again
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={busy || !text.trim()}
              onClick={() => onSubmit(text.trim(), take.voice_session_id)}
            >
              {busy ? <Loader2 size={16} className="spinner" /> : <ArrowRight size={16} />} Submit answer
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
