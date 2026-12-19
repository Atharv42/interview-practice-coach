import React from "react";
import { Loader2, ScanFace } from "lucide-react";
import { PresentationConsentDialog } from "./PresentationConsentDialog";
import type { usePresentationAnalysis } from "../hooks/usePresentationAnalysis";
import type { PresentationContext } from "../types";

type Presentation = ReturnType<typeof usePresentationAnalysis>;

/** Off-by-default switch for presentation analysis, with the consent dialog and status. */
export const PresentationToggle: React.FC<{
  presentation: Presentation;
  context: PresentationContext;
  interviewId?: string;
  disabled?: boolean;
  cameraAvailable?: boolean;
}> = ({ presentation: p, context, interviewId, disabled, cameraAvailable = true }) => (
  <div className="presentation-toggle">
    <label className="toggle-label" title="Optional; analysed in your browser, needs your consent">
      <input
        type="checkbox"
        checked={p.status === "ready" || p.status === "loading" || p.status === "awaiting_consent"}
        disabled={disabled || !cameraAvailable || p.status === "loading"}
        onChange={(e) => (e.target.checked ? p.requestEnable() : void p.disable())}
      />
      <ScanFace size={14} className="icon-primary" />
      <span>Presentation feedback (camera)</span>
    </label>
    {p.status === "loading" && (
      <span className="badge-subtle">
        <Loader2 size={12} className="spinner" /> Loading analyser…
      </span>
    )}
    {p.status === "ready" && (
      <span className={`badge-subtle ${p.faceVisible ? "badge-green" : ""}`}>
        {p.faceVisible ? "Face in view" : "On"}
      </span>
    )}
    {!cameraAvailable && <span className="text-muted">Needs a camera</span>}
    {p.status === "error" && <span className="text-muted">{p.error}</span>}
    {p.status === "awaiting_consent" && (
      <PresentationConsentDialog
        context={context}
        interviewId={interviewId}
        onGranted={p.consentGranted}
        onCancel={p.cancelConsent}
      />
    )}
  </div>
);
