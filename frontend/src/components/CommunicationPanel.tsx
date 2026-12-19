import React from "react";
import { AudioLines } from "lucide-react";
import { AudioMetrics, MetricState } from "../types";

const REASONS: Record<string, string> = {
  no_speech: "no speech was detected",
  insufficient_sample: "the answer was too short to measure reliably",
  provider_did_not_report_confidence: "the speech-to-text service did not report confidence",
  audio_not_decodable: "the recording could not be analysed",
};

const QUALITY_WARNINGS: Record<string, string> = {
  clipping: "The microphone was clipping (too loud); lower its input level.",
  too_quiet: "The recording was very quiet; move closer to the microphone.",
  background_noise: "Background noise was high relative to your voice.",
};

function notAssessed(state: MetricState | undefined): string | null {
  if (!state || state.state === "assessed") return null;
  return REASONS[state.reason ?? ""] ?? state.reason ?? "not measured";
}

const Row: React.FC<{ label: string; state?: MetricState; children: React.ReactNode }> = ({
  label,
  state,
  children,
}) => {
  const gap = notAssessed(state);
  return (
    <tr>
      <th scope="row">{label}</th>
      <td>
        {gap ? (
          <span className="metric-not-assessed" title={gap}>
            Not assessed: {gap}
          </span>
        ) : (
          children
        )}
      </td>
    </tr>
  );
};

/**
 * Delivery observations of a spoken answer, kept visibly separate from the content evaluation.
 * Metrics that could not be measured reliably show "Not assessed" with the reason instead of a
 * misleading number.
 */
export const CommunicationPanel: React.FC<{ metrics: AudioMetrics; title?: string }> = ({
  metrics,
  title = "Delivery observations",
}) => {
  const states = metrics.metric_states ?? {};
  const fillers = Object.entries(metrics.filler_words_breakdown ?? {}).sort((a, b) => b[1] - a[1]);
  const quality = metrics.audio_quality;
  const confidence = metrics.transcript_confidence;
  return (
    <div className="communication-panel">
      <div className="communication-header">
        <AudioLines size={16} /> <strong>{title}</strong>
        <span className="text-muted"> · do not affect your content score</span>
      </div>
      <table className="communication-table">
        <tbody>
          <Row label="Pace" state={states.pace}>
            {Math.round(metrics.words_per_minute)} words/min overall,{" "}
            {Math.round(metrics.articulation_rate_wpm)} while speaking
          </Row>
          <Row label="Filler words" state={states.fillers}>
            {metrics.filler_words_count} ({(metrics.filler_words_ratio * 100).toFixed(1)}% of words)
            {fillers.length > 0 && (
              <span className="text-muted">
                {" "}
                · {fillers.map(([w, n]) => `“${w}” ×${n}`).join(", ")}
              </span>
            )}
          </Row>
          <Row label="Pauses" state={states.pauses}>
            {metrics.pause_count} pause(s), longest {metrics.longest_pause_duration_seconds.toFixed(1)}s
            {metrics.silence_ratio != null && ` · ${Math.round(metrics.silence_ratio * 100)}% silence`}
          </Row>
          <Row label="Transcript confidence" state={states.transcript_confidence}>
            {confidence
              ? `${Math.round(confidence.mean_word_probability * 100)}% average; ${Math.round(
                  confidence.low_confidence_word_ratio * 100
                )}% of words uncertain`
              : "—"}
          </Row>
          <Row label="Recording quality" state={states.audio_quality}>
            {quality
              ? quality.warnings.length
                ? quality.warnings.map((w) => QUALITY_WARNINGS[w] ?? w).join(" ")
                : "Clear recording."
              : "—"}
          </Row>
        </tbody>
      </table>
      {metrics.filler_detection === "contextual_v1" && (
        <p className="text-muted communication-note">
          “like”, “so” and “right” are counted only where they work as fillers, not in phrases
          such as “a tool like Kafka” or “so that”. Natural pauses are normal and are not a fault.
        </p>
      )}
    </div>
  );
};
