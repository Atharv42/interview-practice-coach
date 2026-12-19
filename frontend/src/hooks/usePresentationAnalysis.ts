import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../services/api";
import {
  PresentationAnalyzer,
  PresentationUnavailableError,
} from "../services/presentation";
import type {
  PresentationConsent,
  PresentationContext,
  PresentationSubmission,
} from "../types";

export type PresentationStatus = "off" | "awaiting_consent" | "loading" | "ready" | "error";

/**
 * Optional camera-based presentation analysis (WP9). Off by default; turning it on asks for
 * consent (recorded server-side with the policy version) and only then lazy-loads the
 * analyser. Turning it off withdraws the consent. Nothing here persists between visits.
 */
export function usePresentationAnalysis(context: PresentationContext, interviewId?: string) {
  const [status, setStatus] = useState<PresentationStatus>("off");
  const [error, setError] = useState<string | null>(null);
  const [consent, setConsent] = useState<PresentationConsent | null>(null);
  const [faceVisible, setFaceVisible] = useState(false);
  const analyzerRef = useRef<PresentationAnalyzer | null>(null);
  const pollRef = useRef<number | null>(null);

  const stopPolling = () => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current);
      pollRef.current = null;
    }
  };

  useEffect(
    () => () => {
      stopPolling();
      analyzerRef.current?.close();
      analyzerRef.current = null;
    },
    []
  );

  // A consent is per interview: a different interview needs a new one.
  useEffect(() => {
    if (context !== "interview") return;
    setConsent((c) => (c && c.interview_id !== interviewId ? null : c));
    setStatus((s) => (s === "ready" ? "off" : s));
  }, [context, interviewId]);

  const requestEnable = useCallback(() => {
    setError(null);
    setStatus("awaiting_consent");
  }, []);

  const cancelConsent = useCallback(() => setStatus("off"), []);

  const consentGranted = useCallback(async (granted: PresentationConsent) => {
    setConsent(granted);
    setStatus("loading");
    try {
      analyzerRef.current ??= await PresentationAnalyzer.create();
      setStatus("ready");
    } catch (err) {
      setError(
        err instanceof PresentationUnavailableError
          ? err.message
          : "Presentation analysis could not start."
      );
      setStatus("error");
    }
  }, []);

  const disable = useCallback(async () => {
    stopPolling();
    analyzerRef.current?.stop();
    setStatus("off");
    const current = consent;
    setConsent(null);
    if (current) {
      try {
        await api.withdrawPresentationConsent(current.consent_id, false);
      } catch {
        // Best effort: a stale consent is still rejected server-side once withdrawn.
      }
    }
  }, [consent]);

  const start = useCallback(
    (video: HTMLVideoElement | null) => {
      if (status !== "ready" || !video || !analyzerRef.current) return false;
      analyzerRef.current.start(video);
      stopPolling();
      pollRef.current = window.setInterval(
        () => setFaceVisible(Boolean(analyzerRef.current?.faceVisible)),
        1000
      );
      return true;
    },
    [status]
  );

  /** Stop sampling and package the windows with the consent; null when the feature is off. */
  const finish = useCallback((): PresentationSubmission | null => {
    stopPolling();
    const analyzer = analyzerRef.current;
    if (status !== "ready" || !analyzer || !consent) return null;
    return analyzer.submission(consent.consent_id, analyzer.stop());
  }, [status, consent]);

  return {
    status,
    error,
    consent,
    faceVisible,
    enabled: status === "ready",
    requestEnable,
    cancelConsent,
    consentGranted,
    disable,
    start,
    finish,
  };
}
