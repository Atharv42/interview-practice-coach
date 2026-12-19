import React, { useEffect, useState } from "react";
import { Loader2, ShieldCheck } from "lucide-react";
import { api } from "../services/api";
import type { PresentationConsent, PresentationContext, PresentationPolicy } from "../types";

interface Props {
  context: PresentationContext;
  interviewId?: string;
  onGranted: (consent: PresentationConsent) => void;
  onCancel: () => void;
}

/** Shows the versioned consent text and records the candidate's consent (WP9). */
export const PresentationConsentDialog: React.FC<Props> = ({
  context,
  interviewId,
  onGranted,
  onCancel,
}) => {
  const [policy, setPolicy] = useState<PresentationPolicy | null>(null);
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api
      .getPresentationPolicy()
      .then((p) => alive && setPolicy(p))
      .catch((e) => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      alive = false;
    };
  }, []);

  const accept = async () => {
    if (!policy) return;
    setBusy(true);
    setError(null);
    try {
      onGranted(await api.grantPresentationConsent(policy.policy_version, context, interviewId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return (
    <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="pc-title">
      <div className="modal-content presentation-consent">
        <h3 className="modal-title" id="pc-title">
          <ShieldCheck size={18} /> {policy?.title ?? "Camera-based presentation feedback"}
        </h3>
        <p className="text-muted">{policy?.category ?? ""}</p>
        {!policy && !error && <Loader2 size={20} className="spinner" />}
        {policy && (
          <>
            <ul className="presentation-consent-list">
              {policy.summary.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
            <p className="presentation-consent-small">{policy.retention}</p>
            <p className="presentation-consent-small">
              Analyser: {policy.analyzer}. Consent text version {policy.policy_version}.
            </p>
            <label className="presentation-consent-check">
              <input
                type="checkbox"
                checked={agreed}
                onChange={(e) => setAgreed(e.target.checked)}
              />
              <span>
                I agree to camera-based presentation analysis
                {context === "interview" ? " for this interview" : " for this practice session"}.
              </span>
            </label>
          </>
        )}
        {error && <div className="alert-error">{error}</div>}
        <div className="presentation-consent-actions">
          <button type="button" className="btn-secondary" onClick={onCancel} disabled={busy}>
            Not now
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={accept}
            disabled={!policy || !agreed || busy}
          >
            {busy ? <Loader2 size={16} className="spinner" /> : null}
            <span>Turn on</span>
          </button>
        </div>
      </div>
    </div>
  );
};
