import React, { useCallback, useEffect, useState } from "react";
import { Check, ListChecks, Loader2, Sparkles, Trash2, Undo2 } from "lucide-react";
import { api } from "../services/api";
import {
  BankQuestion,
  GenerateQuestionsResponse,
  InterviewType,
  JobContext,
  QuestionLifecycle,
  ResumeSummary,
} from "../types";

const TYPES: { value: InterviewType; label: string }[] = [
  { value: "mixed", label: "Mixed" },
  { value: "behavioral", label: "Behavioral" },
  { value: "technical", label: "Technical" },
  { value: "system_design", label: "System design" },
  { value: "leadership", label: "Leadership" },
];

const PROVENANCE_LABEL: Record<string, string> = {
  approved_bank: "curated bank",
  generated: "tailored by AI",
  user_entered: "added by you",
};

const REASON_LABEL: Record<string, string> = {
  exact_duplicate: "same as an existing question",
  near_duplicate: "too similar to an existing question",
  ungrounded_reference: "named something not in your job or resume",
  presumed_experience: "assumed experience your resume does not show",
  type_not_requested: "wrong question type",
  too_short: "too short",
  over_requested_count: "more than requested",
};

function warningText(code: string): string {
  const [key, n] = code.split(":");
  switch (key) {
    case "ai_generation_not_configured":
      return "AI generation is not set up on the server, so these come from the curated bank.";
    case "ai_generation_failed":
      return "The AI provider was unavailable, so these come from the curated bank.";
    case "no_grounded_questions":
      return "No AI draft passed the checks, so these come from the curated bank.";
    case "ungrounded_skills_dropped":
      return `${n} skill tag(s) not found in your job or resume were removed.`;
    case "fewer_than_requested":
      return `Only ${n} question(s) passed the checks.`;
    default:
      return code;
  }
}

const QuestionItem: React.FC<{
  q: BankQuestion;
  busy: boolean;
  onLifecycle?: (lifecycle: QuestionLifecycle) => void;
}> = ({ q, busy, onLifecycle }) => {
  const basis = q.grounding.filter((g) => g.kind === "skill");
  return (
    <li className="question-item">
      <div className="question-item-text">{q.text}</div>
      <div className="chip-row">
        <span className="badge-subtle">{q.question_type.replace("_", " ")}</span>
        {q.difficulty && <span className="badge-subtle">{q.difficulty}</span>}
        <span className={`badge-subtle prov-${q.provenance}`}>{PROVENANCE_LABEL[q.provenance] ?? q.provenance}</span>
        {!q.shared && <span className={`badge-subtle life-${q.lifecycle}`}>{q.lifecycle}</span>}
        {q.skills.map((s) => (
          <span key={s} className="chip">{s}</span>
        ))}
      </div>
      {basis.length > 0 && (
        <p className="text-muted resume-note">
          Based on: {basis.map((g) => `${g.value} (${g.source === "resume" ? "your resume" : "job description"})`).join(", ")}
        </p>
      )}
      {q.expected_concepts.length > 0 && (
        <details>
          <summary className="text-muted">What a strong answer covers</summary>
          <ul className="interview-list">
            {q.expected_concepts.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </details>
      )}
      {onLifecycle && !q.shared && (
        <div className="question-actions">
          {q.lifecycle !== "approved" && (
            <button type="button" className="btn-secondary btn-sm" disabled={busy} onClick={() => onLifecycle("approved")}>
              <Check size={14} /> Use in practice
            </button>
          )}
          {q.lifecycle === "approved" && (
            <button type="button" className="btn-secondary btn-sm" disabled={busy} onClick={() => onLifecycle("draft")}>
              <Undo2 size={14} /> Back to draft
            </button>
          )}
          <button type="button" className="btn-secondary btn-sm" disabled={busy} onClick={() => onLifecycle("retired")}>
            <Trash2 size={14} /> Discard
          </button>
        </div>
      )}
    </li>
  );
};

export const QuestionStudio: React.FC<{
  contexts: JobContext[];
  resumes: ResumeSummary[];
  defaultJobContextId?: string | null;
  defaultResumeId?: string | null;
}> = ({ contexts, resumes, defaultJobContextId, defaultResumeId }) => {
  const [jobId, setJobId] = useState<string>("");
  const [resumeId, setResumeId] = useState<string>("");
  const [type, setType] = useState<InterviewType>("mixed");
  const [count, setCount] = useState(5);
  const [result, setResult] = useState<GenerateQuestionsResponse | null>(null);
  const [mine, setMine] = useState<BankQuestion[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setJobId((v) => v || defaultJobContextId || ""), [defaultJobContextId]);
  useEffect(() => setResumeId((v) => v || defaultResumeId || ""), [defaultResumeId]);

  const loadMine = useCallback(async () => {
    setMine(await api.listBankQuestions({ mine_only: true }));
  }, []);

  useEffect(() => {
    void loadMine().catch(() => undefined);
  }, [loadMine]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  };

  const generate = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      setResult(
        await api.generateQuestions({
          job_context_id: jobId || null,
          resume_id: resumeId || null,
          interview_type: type,
          count,
        })
      );
      await loadMine();
    });
  };

  const changeLifecycle = (q: BankQuestion, lifecycle: QuestionLifecycle) =>
    void run(async () => {
      const updated = await api.setQuestionLifecycle(q.question_id, lifecycle);
      setResult((r) =>
        r ? { ...r, questions: r.questions.map((x) => (x.question_id === updated.question_id ? updated : x)) } : r
      );
      await loadMine();
    });

  const approvedCount = mine.filter((q) => q.lifecycle === "approved").length;

  return (
    <div className="card">
      <div className="card-title-row">
        <ListChecks size={20} />
        <h2 className="card-title">Tailored practice questions</h2>
      </div>
      <p className="text-muted resume-note">
        Questions are drafted from your target job and resume, then checked: anything that names a company,
        product or achievement not in your job description or resume is discarded. Questions you mark
        "Use in practice" are asked first in interviews for that job.
      </p>
      {error && <div className="alert-error">{error}</div>}
      <form onSubmit={generate}>
        <div className="interview-setup-row">
          <div className="form-group">
            <label className="form-label" htmlFor="qs-job">Target job</label>
            <select id="qs-job" className="form-select" value={jobId} onChange={(e) => setJobId(e.target.value)}>
              <option value="">Choose a saved job</option>
              {contexts.map((c) => (
                <option key={c.job_context_id} value={c.job_context_id}>
                  {c.role_title}
                  {c.company_name ? ` at ${c.company_name}` : ""}
                </option>
              ))}
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="qs-resume">Resume</label>
            <select id="qs-resume" className="form-select" value={resumeId} onChange={(e) => setResumeId(e.target.value)}>
              <option value="">None</option>
              {resumes.map((r) => (
                <option key={r.resume_id} value={r.resume_id}>{r.filename}</option>
              ))}
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="qs-type">Type</label>
            <select id="qs-type" className="form-select" value={type} onChange={(e) => setType(e.target.value as InterviewType)}>
              {TYPES.map((t) => (
                <option key={t.value} value={t.value}>{t.label}</option>
              ))}
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="qs-count">How many</label>
            <input id="qs-count" type="number" min={1} max={10} className="form-input" value={count}
              onChange={(e) => setCount(Math.max(1, Math.min(10, Number(e.target.value) || 1)))} />
          </div>
        </div>
        <button type="submit" className="btn-primary" disabled={busy || !jobId}>
          {busy ? <Loader2 size={16} className="spinner" /> : <Sparkles size={16} />} Generate questions
        </button>
        {!contexts.length && <p className="text-muted resume-note">Save a target job above first.</p>}
      </form>

      {result && (
        <div className="jd-card">
          <div className="form-label">
            {result.method === "ai" ? "New drafts (review them below)" : "Suggestions from the curated bank"}
          </div>
          {result.warnings.map((w) => (
            <div key={w} className="resume-notice">{warningText(w)}</div>
          ))}
          <ul className="question-list">
            {result.questions.map((q) => (
              <QuestionItem key={q.question_id} q={q} busy={busy} onLifecycle={(l) => changeLifecycle(q, l)} />
            ))}
          </ul>
          {result.rejected.length > 0 && (
            <details>
              <summary className="text-muted">{result.rejected.length} draft(s) discarded by the checks</summary>
              <ul className="interview-list">
                {result.rejected.map((r, i) => (
                  <li key={i}>
                    {r.text} <span className="badge-subtle">{REASON_LABEL[r.reason] ?? r.reason}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}

      {mine.length > 0 && (
        <div className="jd-card">
          <div className="form-label">
            Your questions ({approvedCount} in practice, {mine.length - approvedCount} draft)
          </div>
          <ul className="question-list">
            {mine.map((q) => (
              <QuestionItem key={q.question_id} q={q} busy={busy} onLifecycle={(l) => changeLifecycle(q, l)} />
            ))}
          </ul>
        </div>
      )}
    </div>
  );
};
