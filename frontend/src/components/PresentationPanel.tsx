import React from "react";
import { ScanFace } from "lucide-react";
import { PRESENTATION_CATEGORY, PresentationAssessment } from "../types";

const LEVEL_LABEL: Record<string, string> = {
  within_typical_range: "Typical",
  worth_reviewing: "Worth reviewing",
  mostly_out_of_view: "Out of view",
  still: "Still",
  moderate: "Moderate",
  animated: "Animated",
};

const DIMENSION_GAPS: Record<string, string> = {
  low_tracking_quality: "tracking was too unreliable",
  pose_not_tracked: "shoulders and hands were not in view",
};

/**
 * Professional Presentation & Non-verbal Communication (WP9): descriptive observations, kept
 * separate from content scores. Not assessed states show the reason instead of a number.
 */
export const PresentationPanel: React.FC<{
  presentation: PresentationAssessment | null | undefined;
  hideWhenOff?: boolean;
}> = ({ presentation, hideWhenOff = false }) => {
  if (!presentation) return null;
  if (hideWhenOff && presentation.reason === "camera_off") return null;
  return (
    <div className="communication-panel presentation-panel">
      <div className="communication-header">
        <ScanFace size={16} /> <strong>{PRESENTATION_CATEGORY}</strong>
        <span className="text-muted"> · does not affect your content score</span>
      </div>
      {presentation.state === "not_assessed" ? (
        <span className="metric-not-assessed">
          Not assessed: {presentation.message ?? presentation.reason}
        </span>
      ) : (
        <>
          <table className="communication-table">
            <tbody>
              {presentation.dimensions.map((d) => (
                <tr key={d.key}>
                  <th scope="row">{d.label}</th>
                  <td>
                    {d.state === "not_assessed" ? (
                      <span className="metric-not-assessed">
                        Not assessed: {DIMENSION_GAPS[d.reason ?? ""] ?? d.reason}
                      </span>
                    ) : (
                      <>
                        {d.level && (
                          <span
                            className={`badge-subtle presentation-level level-${d.level}`}
                          >
                            {LEVEL_LABEL[d.level] ?? d.level}
                          </span>
                        )}{" "}
                        {d.observation}
                        {d.uncertainty && d.uncertainty !== "low" && (
                          <span className="text-muted"> ({d.uncertainty} uncertainty)</span>
                        )}
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="presentation-meta text-muted">
            {presentation.observed_seconds.toFixed(0)}s observed
            {presentation.tracking_quality != null &&
              ` · face tracked in ${Math.round(presentation.tracking_quality * 100)}% of frames`}
          </div>
        </>
      )}
      <p className="presentation-disclaimer">{presentation.disclaimer}</p>
    </div>
  );
};
