import React, { useState } from "react";
import { Check, Loader2, Pencil, Plus, RefreshCw, Trash2, X } from "lucide-react";
import { api } from "../services/api";
import { FieldCorrection, ResumeDetail, ResumeField, ResumeSection } from "../types";

const SECTION_LABELS: Record<ResumeSection, string> = {
  summary: "Summary",
  skills: "Skills",
  experience: "Experience",
  education: "Education",
  projects: "Projects",
  certifications: "Certifications",
};

const PROVENANCE_LABELS: Record<string, string> = {
  extracted: "extracted",
  llm_extracted: "AI-structured",
  user_entered: "edited by you",
  user_verified: "confirmed by you",
};

const WARNING_LABELS: Record<string, string> = {
  text_truncated: "The resume is very long; only the first part was read.",
  pages_truncated: "Only the first pages of the PDF were read.",
  ai_structuring_not_configured: "AI structuring is not configured, so only rule-based extraction was used.",
  ai_structuring_failed: "AI structuring was unavailable, so only rule-based extraction was used.",
};

/** The main editable text of a field, by section. */
function mainKey(field: ResumeField): string {
  if (field.section === "skills") return "name";
  if (field.section === "experience") return "heading";
  if (field.section === "projects") return "name";
  if (field.section === "summary" && field.key === "years_experience") return "years";
  return "text";
}

function describe(field: ResumeField): string {
  const v = field.value as Record<string, unknown>;
  if (field.section === "summary" && field.key === "years_experience") {
    return `About ${v.years} years of experience (estimated from dates)`;
  }
  if (field.section === "experience") {
    const dates = [v.start, v.end].filter(Boolean).join(" to ");
    return dates ? `${v.heading ?? ""} (${dates})` : String(v.heading ?? "");
  }
  if (field.section === "education") return [v.text, v.year && !String(v.text).includes(String(v.year)) ? v.year : ""].filter(Boolean).join(", ");
  return String(v[mainKey(field)] ?? "");
}

function warningText(w: string): string {
  if (w.startsWith("ai_values_dropped_not_in_resume")) {
    return "Some AI suggestions were discarded because they do not appear in your resume.";
  }
  return WARNING_LABELS[w] ?? w;
}

export const ResumeReview: React.FC<{
  resume: ResumeDetail;
  onChange: (resume: ResumeDetail) => void;
  onDeleted: (resumeId: string) => void;
}> = ({ resume, onChange, onDeleted }) => {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [newSkill, setNewSkill] = useState("");
  const [useAi, setUseAi] = useState(false);

  const run = async (action: () => Promise<ResumeDetail | void>) => {
    setBusy(true);
    setError(null);
    try {
      const updated = await action();
      if (updated) onChange(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  };

  const correct = (corrections: FieldCorrection[]) =>
    run(() => api.correctResume(resume.resume_id, corrections));

  const saveEdit = (field: ResumeField) => {
    const key = mainKey(field);
    const value: Record<string, unknown> = { ...field.value };
    value[key] = key === "years" ? Number(draft) : draft.trim();
    setEditing(null);
    void correct([{ section: field.section, key: field.key, action: "set", value }]);
  };

  const sections = (Object.keys(SECTION_LABELS) as ResumeSection[]).filter(
    (s) => s === "skills" || (resume.sections[s]?.length ?? 0) > 0
  );

  return (
    <div className="resume-review">
      <div className="resume-review-header">
        <div>
          <strong>{resume.filename}</strong>{" "}
          <span className="badge-subtle">{resume.file_type}</span>{" "}
          <span className="badge-subtle">{resume.parse_method}</span>
          {resume.reused && <span className="badge-subtle">already uploaded</span>}
        </div>
        <div className="resume-review-actions">
          <label className="inline-check">
            <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} /> Use AI
          </label>
          <button
            type="button"
            className="btn-secondary btn-sm"
            disabled={busy}
            onClick={() => void run(() => api.reparseResume(resume.resume_id, useAi))}
            title="Re-extract; your edits, confirmations and removals are kept"
          >
            <RefreshCw size={14} /> Re-extract
          </button>
          <button
            type="button"
            className="btn-secondary btn-sm"
            disabled={busy}
            onClick={() =>
              void run(async () => {
                await api.deleteResume(resume.resume_id);
                onDeleted(resume.resume_id);
              })
            }
          >
            <Trash2 size={14} /> Delete
          </button>
          {busy && <Loader2 size={16} className="spinner" />}
        </div>
      </div>
      <p className="text-muted resume-note">
        Check what was read from your resume. Confirm what is right, fix or remove what is wrong.
        Re-extracting never overwrites your changes. The original file is not stored.
      </p>
      {resume.warnings.map((w) => (
        <div key={w} className="resume-warning">{warningText(w)}</div>
      ))}
      {resume.skipped_user_fields > 0 && (
        <div className="resume-warning">
          Kept {resume.skipped_user_fields} field(s) you had edited, confirmed or removed.
        </div>
      )}
      {error && <div className="alert-error">{error}</div>}

      {sections.map((section) => (
        <div key={section} className="resume-section">
          <div className="form-label">{SECTION_LABELS[section]}</div>
          {(resume.sections[section] ?? []).length === 0 && (
            <p className="text-muted">Nothing found.</p>
          )}
          <ul className="resume-fields">
            {(resume.sections[section] ?? []).map((field) => {
              const id = `${field.section}:${field.key}`;
              const machine = field.provenance === "extracted" || field.provenance === "llm_extracted";
              return (
                <li key={id} className={`resume-field prov-${field.provenance}`}>
                  {editing === id ? (
                    <>
                      <input
                        className="form-input"
                        value={draft}
                        onChange={(e) => setDraft(e.target.value)}
                        aria-label={`Edit ${SECTION_LABELS[section]}`}
                      />
                      <button type="button" className="btn-secondary btn-sm" onClick={() => saveEdit(field)} disabled={!draft.trim()}>
                        <Check size={14} /> Save
                      </button>
                      <button type="button" className="btn-secondary btn-sm" onClick={() => setEditing(null)}>
                        <X size={14} />
                      </button>
                    </>
                  ) : (
                    <>
                      <span className="resume-field-text">{describe(field)}</span>
                      <span className="badge-subtle">{PROVENANCE_LABELS[field.provenance] ?? field.provenance}</span>
                      {machine && (
                        <button type="button" className="icon-btn" title="Confirm" disabled={busy}
                          onClick={() => void correct([{ section: field.section, key: field.key, action: "verify" }])}>
                          <Check size={14} />
                        </button>
                      )}
                      <button type="button" className="icon-btn" title="Edit" disabled={busy}
                        onClick={() => {
                          setEditing(id);
                          setDraft(String((field.value as Record<string, unknown>)[mainKey(field)] ?? ""));
                        }}>
                        <Pencil size={14} />
                      </button>
                      <button type="button" className="icon-btn" title="Remove" disabled={busy}
                        onClick={() => void correct([{ section: field.section, key: field.key, action: "remove" }])}>
                        <X size={14} />
                      </button>
                    </>
                  )}
                </li>
              );
            })}
          </ul>
          {section === "skills" && (
            <div className="resume-add-skill">
              <input
                className="form-input"
                value={newSkill}
                placeholder="Add a skill"
                maxLength={80}
                onChange={(e) => setNewSkill(e.target.value)}
              />
              <button
                type="button"
                className="btn-secondary btn-sm"
                disabled={busy || !newSkill.trim()}
                onClick={() => {
                  const name = newSkill.trim();
                  setNewSkill("");
                  void correct([{ section: "skills", action: "set", value: { name } }]);
                }}
              >
                <Plus size={14} /> Add
              </button>
            </div>
          )}
        </div>
      ))}
      {resume.removed_count > 0 && (
        <p className="text-muted">{resume.removed_count} removed item(s) are hidden and will not be re-extracted.</p>
      )}
    </div>
  );
};
