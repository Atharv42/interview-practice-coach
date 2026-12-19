import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  ClipboardList,
  Flag,
  HelpCircle,
  Loader2,
  MessageSquareText,
  Play,
  RefreshCw,
  Keyboard,
  Mic,
  SkipForward,
  Volume2,
  VolumeX,
  XCircle,
} from "lucide-react";
import { api } from "../services/api";
import { getTtsProvider, loadReadAloudPreference, saveReadAloudPreference } from "../services/tts";
import { CommunicationPanel } from "./CommunicationPanel";
import { PresentationPanel } from "./PresentationPanel";
import { RubricFeedback } from "./RubricFeedback";
import { VoiceAnswer } from "./VoiceAnswer";
import {
  InterviewAnswer,
  InterviewCoverageItem,
  InterviewDetail,
  InterviewDifficulty,
  InterviewSummary,
  InterviewTurn,
  InterviewType,
  JobContext,
  ResumeSummary,
} from "../types";

const INTERVIEW_TYPES: { value: InterviewType; label: string }[] = [
  { value: "mixed", label: "Mixed (all categories)" },
  { value: "behavioral", label: "Behavioral" },
  { value: "technical", label: "Technical" },
  { value: "system_design", label: "System design" },
  { value: "leadership", label: "Leadership" },
];

const DIFFICULTIES: { value: InterviewDifficulty | ""; label: string }[] = [
  { value: "", label: "Any level" },
  { value: "junior", label: "Junior" },
  { value: "mid", label: "Mid" },
  { value: "senior", label: "Senior" },
  { value: "staff", label: "Staff" },
];

const POLL_INTERVAL_MS = 2000;
const MAX_CLARIFY_CHARS = 500;

const AnswerEcho: React.FC<{ answer: InterviewAnswer }> = ({ answer }) => (
  <>
    <blockquote className="interview-answer-echo">
      {answer.input_mode === "voice" && (
        <span className="badge-subtle">
          <Mic size={12} /> spoken{answer.transcript_edited ? " · transcript corrected" : ""}
        </span>
      )}{" "}
      {answer.answer_text}
    </blockquote>
    {answer.communication && <CommunicationPanel metrics={answer.communication} />}
    <PresentationPanel presentation={answer.presentation} hideWhenOff />
  </>
);

const TURN_KIND_LABEL: Record<string, string> = {
  follow_up: "Follow-up",
  clarification: "Clarification",
};

function formatMinutes(seconds: number): string {
  const minutes = Math.max(0, Math.round(seconds / 60));
  return minutes === 1 ? "1 min" : `${minutes} min`;
}

const CoverageTable: React.FC<{ coverage: InterviewCoverageItem[] }> = ({ coverage }) => {
  if (coverage.length === 0) return null;
  return (
    <div className="interview-coverage">
      <div className="form-label">Coverage</div>
      <table className="rubric-table">
        <thead>
          <tr>
            <th>Area</th>
            <th>Planned</th>
            <th>Answered</th>
            <th>Assessed</th>
            <th>Follow-ups</th>
            <th>Avg score</th>
          </tr>
        </thead>
        <tbody>
          {coverage.map((c) => (
            <tr key={c.category}>
              <td>
                {c.category.replace("_", " ")}
                {c.competencies.length > 0 && (
                  <div className="text-muted interview-coverage-comp">{c.competencies.join(", ").replace(/_/g, " ")}</div>
                )}
              </td>
              <td>{c.planned}</td>
              <td>{c.answered}</td>
              <td>{c.assessed}</td>
              <td>{c.follow_ups}</td>
              <td>{c.average_score ?? "Not assessed"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-muted interview-notice">
        Not assessed means there was no scored evidence yet. It does not mean the area is weak.
      </p>
    </div>
  );
};
const MAX_ANSWER_CHARS = 8000;

function newIdempotencyKey(turnId: string): string {
  const random =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `ans-${turnId}-${random}`.slice(0, 128);
}

const EvaluationPanel: React.FC<{
  turn: InterviewTurn;
  onRetry: (answerId: string) => void;
  busy: boolean;
}> = ({ turn, onRetry, busy }) => {
  const evaluation = turn.evaluation;
  if (!turn.answer) return null;
  if (!evaluation || evaluation.status === "pending" || evaluation.status === "running") {
    return (
      <div className="interview-eval interview-eval-pending" role="status">
        <Loader2 size={16} className="spinner" />
        <span>Feedback is being prepared. You can continue to the next question meanwhile.</span>
      </div>
    );
  }
  if (evaluation.status === "failed") {
    return (
      <div className="interview-eval interview-eval-failed" role="alert">
        <XCircle size={16} />
        <span>Feedback could not be generated ({evaluation.error_code ?? "error"}). No score was invented.</span>
        <button
          type="button"
          className="btn-secondary btn-sm"
          disabled={busy}
          onClick={() => onRetry(turn.answer!.answer_id)}
        >
          <RefreshCw size={14} /> Retry
        </button>
      </div>
    );
  }
  const result = evaluation.result ?? {};
  return (
    <div className="interview-eval interview-eval-ready">
      <div className="interview-eval-header">
        <CheckCircle2 size={16} />
        <strong>Feedback ready</strong>
        <span className="badge-subtle">{evaluation.rubric_version ?? "unversioned"}</span>
        {evaluation.version > 1 && <span className="badge-subtle">attempt {evaluation.version}</span>}
      </div>
      {result.schema_version ? (
        <RubricFeedback result={result} />
      ) : (
        <>
      {result.top_strengths && result.top_strengths.length > 0 && (
        <div>
          <div className="form-label">Strengths</div>
          <ul className="interview-list">
            {result.top_strengths.map((s, i) => (
              <li key={`s-${i}`}>{s}</li>
            ))}
          </ul>
        </div>
      )}
      {result.areas_for_improvement && result.areas_for_improvement.length > 0 && (
        <div>
          <div className="form-label">To improve</div>
          <ul className="interview-list">
            {result.areas_for_improvement.map((s, i) => (
              <li key={`i-${i}`}>{s}</li>
            ))}
          </ul>
        </div>
      )}
      {result.notice && <p className="text-muted interview-notice">{result.notice}</p>}
        </>
      )}
    </div>
  );
};

export const InterviewRunner: React.FC = () => {
  const [interview, setInterview] = useState<InterviewDetail | null>(null);
  const [recent, setRecent] = useState<InterviewSummary[]>([]);
  const [roleTitle, setRoleTitle] = useState("");
  const [interviewType, setInterviewType] = useState<InterviewType>("mixed");
  const [difficulty, setDifficulty] = useState<InterviewDifficulty | "">("");
  const [questionCount, setQuestionCount] = useState(5);
  const [adaptive, setAdaptive] = useState(true);
  const [timeLimit, setTimeLimit] = useState("");
  const [clarifyText, setClarifyText] = useState("");
  const [clarifyOpen, setClarifyOpen] = useState(false);
  const [answerText, setAnswerText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pendingKey = useRef<{ turnId: string; text: string; key: string } | null>(null);
  const [answerMode, setAnswerMode] = useState<"text" | "voice">("text");
  const [readAloud, setReadAloud] = useState<boolean>(() => loadReadAloudPreference());
  const tts = useRef(getTtsProvider());
  const spokenRef = useRef<string>("");
  const [jobContexts, setJobContexts] = useState<JobContext[]>([]);
  const [resumes, setResumes] = useState<ResumeSummary[]>([]);
  const [jobContextId, setJobContextId] = useState("");
  const [resumeId, setResumeId] = useState("");

  const loadRecent = useCallback(async () => {
    try {
      const list = await api.listInterviews(10);
      setRecent(list.interviews);
    } catch {
      setRecent([]);
    }
  }, []);

  useEffect(() => {
    void loadRecent();
  }, [loadRecent]);

  // Optional context from the Profile & Resume tab; the defaults are preselected.
  useEffect(() => {
    void (async () => {
      try {
        const [contexts, resumeList, profile] = await Promise.all([
          api.listJobContexts(),
          api.listResumes(),
          api.getProfile(),
        ]);
        setJobContexts(contexts);
        setResumes(resumeList);
        setJobContextId(profile.default_job_context_id ?? "");
        setResumeId(profile.default_resume_id ?? "");
      } catch {
        // optional context; setup still works with a role alone
      }
    })();
  }, []);

  // Poll while any evaluation of this interview is still pending.
  useEffect(() => {
    if (!interview || interview.pending_evaluations === 0) return;
    const id = window.setTimeout(async () => {
      try {
        setInterview(await api.getInterview(interview.interview_id));
      } catch {
        // keep the current view; the next action will surface errors
      }
    }, POLL_INTERVAL_MS);
    return () => window.clearTimeout(id);
  }, [interview]);

  const run = async (action: () => Promise<InterviewDetail | void>) => {
    setBusy(true);
    setError(null);
    try {
      const updated = await action();
      if (updated) setInterview(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed.");
      if (interview) {
        try {
          setInterview(await api.getInterview(interview.interview_id));
        } catch {
          // ignore
        }
      }
    } finally {
      setBusy(false);
    }
  };

  const handleCreate = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const created = await api.createInterview({
        role_title: roleTitle.trim() || null,
        job_context_id: jobContextId || null,
        resume_id: resumeId || null,
        interview_type: interviewType,
        difficulty: difficulty || null,
        question_count: questionCount,
        adaptive,
        time_budget_minutes: timeLimit.trim() === "" ? null : Number(timeLimit),
      });
      return api.interviewAction(created.interview_id, "start", created.version);
    });
  };

  const current = interview?.current_turn ?? null;

  // Interviewer speech: read each new question (and clarification answers) aloud when enabled.
  const speakable =
    current && current.status === "asked" && interview?.status === "active"
      ? [current.question_text, ...(current.clarifications ?? []).map((c) => c.response_text)]
      : [];
  const speakKey = current ? `${current.turn_id}:${speakable.length}` : "";
  useEffect(() => {
    if (!readAloud || !speakKey || speakKey === spokenRef.current || speakable.length === 0) return;
    spokenRef.current = speakKey;
    void tts.current.speak(speakable[speakable.length - 1]);
  }, [readAloud, speakKey]);
  useEffect(() => () => tts.current.cancel(), []);

  const toggleReadAloud = () => {
    const next = !readAloud;
    setReadAloud(next);
    saveReadAloudPreference(next);
    if (!next) {
      tts.current.cancel();
    } else {
      spokenRef.current = "";
    }
  };

  const handleSubmitVoice = (text: string, voiceSessionId: string) => {
    if (!interview || !current) return;
    const marker = `${voiceSessionId}:${text}`;
    if (
      !pendingKey.current ||
      pendingKey.current.turnId !== current.turn_id ||
      pendingKey.current.text !== marker
    ) {
      pendingKey.current = { turnId: current.turn_id, text: marker, key: newIdempotencyKey(current.turn_id) };
    }
    const key = pendingKey.current.key;
    void run(async () => {
      await api.submitInterviewAnswer(
        interview.interview_id,
        current.turn_id,
        text,
        key,
        interview.version,
        voiceSessionId
      );
      pendingKey.current = null;
      return api.getInterview(interview.interview_id);
    });
  };

  const handleSubmitAnswer = () => {
    if (!interview || !current) return;
    const text = answerText.trim();
    if (!text) return;
    // Reuse the same key when re-sending identical text (e.g. after a network error).
    if (
      !pendingKey.current ||
      pendingKey.current.turnId !== current.turn_id ||
      pendingKey.current.text !== text
    ) {
      pendingKey.current = { turnId: current.turn_id, text, key: newIdempotencyKey(current.turn_id) };
    }
    const key = pendingKey.current.key;
    void run(async () => {
      await api.submitInterviewAnswer(interview.interview_id, current.turn_id, text, key, interview.version);
      pendingKey.current = null;
      setAnswerText("");
      return api.getInterview(interview.interview_id);
    });
  };

  const handleClarify = () => {
    if (!interview || !current) return;
    void run(async () => {
      const updated = await api.requestInterviewClarification(
        interview.interview_id,
        current.turn_id,
        clarifyText,
        interview.version
      );
      setClarifyText("");
      setClarifyOpen(false);
      return updated;
    });
  };

  const handleRetry = (answerId: string) => {
    if (!interview) return;
    void run(async () => {
      await api.retryInterviewEvaluation(answerId);
      return api.getInterview(interview.interview_id);
    });
  };

  const resetToSetup = () => {
    tts.current.cancel();
    spokenRef.current = "";
    setInterview(null);
    setAnswerText("");
    setClarifyText("");
    setClarifyOpen(false);
    setError(null);
    void loadRecent();
  };

  // ---------------------------------------------------------------- setup
  if (!interview) {
    return (
      <div className="interview-runner">
        <div className="card">
          <div className="card-title-row">
            <MessageSquareText size={20} />
            <h2 className="card-title">Text interview</h2>
          </div>
          <p className="card-description">
            Answer questions in writing, one at a time. Feedback is prepared in the background and
            never invented if the evaluator is unavailable.
          </p>
          <form onSubmit={handleCreate} className="interview-setup-form">
            <div className="interview-setup-row">
              <div className="form-group">
                <label className="form-label" htmlFor="iv-jc">Target job</label>
                <select
                  id="iv-jc"
                  className="form-select"
                  value={jobContextId}
                  onChange={(e) => setJobContextId(e.target.value)}
                >
                  <option value="">None (enter a role below)</option>
                  {jobContexts.map((c) => (
                    <option key={c.job_context_id} value={c.job_context_id}>
                      {c.role_title}
                      {c.company_name ? ` at ${c.company_name}` : ""}
                    </option>
                  ))}
                </select>
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor="iv-resume">Resume</label>
                <select
                  id="iv-resume"
                  className="form-select"
                  value={resumeId}
                  onChange={(e) => setResumeId(e.target.value)}
                >
                  <option value="">None</option>
                  {resumes.map((r) => (
                    <option key={r.resume_id} value={r.resume_id}>{r.filename}</option>
                  ))}
                </select>
              </div>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="iv-role">
                {jobContextId ? "Role (optional, overrides the target job)" : "Target role *"}
              </label>
              <input
                id="iv-role"
                className="form-input"
                value={roleTitle}
                onChange={(e) => setRoleTitle(e.target.value)}
                placeholder="e.g. Backend Engineer"
                minLength={2}
                maxLength={120}
                required={!jobContextId}
              />
            </div>
            <div className="interview-setup-row">
              <div className="form-group">
                <label className="form-label" htmlFor="iv-type">Interview type</label>
                <select
                  id="iv-type"
                  className="form-select"
                  value={interviewType}
                  onChange={(e) => setInterviewType(e.target.value as InterviewType)}
                >
                  {INTERVIEW_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>{t.label}</option>
                  ))}
                </select>
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor="iv-level">Level</label>
                <select
                  id="iv-level"
                  className="form-select"
                  value={difficulty}
                  onChange={(e) => setDifficulty(e.target.value as InterviewDifficulty | "")}
                >
                  {DIFFICULTIES.map((d) => (
                    <option key={d.label} value={d.value}>{d.label}</option>
                  ))}
                </select>
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor="iv-count">Questions</label>
                <input
                  id="iv-count"
                  type="number"
                  className="form-input"
                  min={1}
                  max={10}
                  value={questionCount}
                  onChange={(e) => setQuestionCount(Math.max(1, Math.min(10, Number(e.target.value) || 1)))}
                />
              </div>
            </div>
            <div className="interview-setup-row">
              <div className="form-group">
                <label className="form-label" htmlFor="iv-time">Time limit (minutes)</label>
                <input
                  id="iv-time"
                  type="number"
                  className="form-input"
                  min={0}
                  max={120}
                  value={timeLimit}
                  onChange={(e) => setTimeLimit(e.target.value)}
                  placeholder="Auto (0 = no limit)"
                />
              </div>
              <div className="form-group interview-setup-check">
                <label className="form-label" htmlFor="iv-adaptive">
                  <input
                    id="iv-adaptive"
                    type="checkbox"
                    checked={adaptive}
                    onChange={(e) => setAdaptive(e.target.checked)}
                  />{" "}
                  Adaptive interviewer
                </label>
                <span className="text-muted">
                  Asks follow-ups on gaps, clarifies thin answers and adjusts difficulty one level
                  either way.
                </span>
              </div>
            </div>
            {error && (
              <div className="alert-error"><AlertCircle size={16} /> {error}</div>
            )}
            <button type="submit" className="btn-primary" disabled={busy || (!jobContextId && roleTitle.trim().length < 2)}>
              {busy ? <Loader2 size={16} className="spinner" /> : <Play size={16} />} Start interview
            </button>
          </form>
        </div>

        {recent.length > 0 && (
          <div className="card">
            <div className="card-title-row">
              <ClipboardList size={18} />
              <h3 className="card-title">Recent interviews</h3>
            </div>
            <ul className="interview-recent">
              {recent.map((r) => (
                <li key={r.interview_id}>
                  <button
                    type="button"
                    className="btn-secondary btn-sm"
                    onClick={() => void run(() => api.getInterview(r.interview_id))}
                  >
                    {r.role_title} · {r.interview_type} · {r.status}
                  </button>
                  <span className="text-muted"> {new Date(r.created_at).toLocaleString()}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    );
  }

  const answeredTurns = interview.turns.filter((t) => t.status === "answered");
  const isFinished = interview.status === "completed" || interview.status === "abandoned";
  const orchestration = interview.orchestration;
  const planPosition = (current?.plan_index ?? orchestration?.plan_cursor ?? interview.current_turn_index) + 1;
  const lastDecision = interview.last_decision;
  const whyCurrent =
    current && lastDecision && lastDecision.to_turn_id === current.turn_id && lastDecision.action !== "start"
      ? lastDecision.reason
      : null;
  const currentKind = current?.turn_kind ?? "question";
  const clarifications = current?.clarifications ?? [];

  // ---------------------------------------------------------------- active / finished
  return (
    <div className="interview-runner">
      <div className="card">
        <div className="card-header">
          <div className="card-title-row">
            <MessageSquareText size={20} />
            <h2 className="card-title">{interview.role_title}</h2>
            <span className="badge-subtle">{interview.interview_type}</span>
            <span className="badge-subtle">{interview.status}</span>
          </div>
          <span className="text-muted">
            {isFinished
              ? `${interview.answered_count} answered`
              : `Question ${planPosition} of ${interview.planned_question_count}`}
            {!isFinished && orchestration?.time_left_seconds != null &&
              ` · about ${formatMinutes(orchestration.time_left_seconds)} left`}
            {orchestration?.adaptive && ` · ${orchestration.follow_ups_used} follow-up(s)`}
          </span>
        </div>

        {error && (
          <div className="alert-error"><AlertCircle size={16} /> {error}</div>
        )}

        {interview.status === "draft" && (
          <button
            type="button"
            className="btn-primary"
            disabled={busy}
            onClick={() => void run(() => api.interviewAction(interview.interview_id, "start", interview.version))}
          >
            <Play size={16} /> Start
          </button>
        )}

        {interview.status === "active" && current && (
          <div className="interview-question">
            {currentKind !== "question" && (
              <span className="badge-subtle interview-kind">{TURN_KIND_LABEL[currentKind] ?? currentKind}</span>
            )}
            <div className="interview-question-row">
              <p className="interview-question-text">{current.question_text}</p>
              {tts.current.isSupported() && (
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  onClick={toggleReadAloud}
                  aria-pressed={readAloud}
                  title="The interviewer reads each question aloud using your browser's voice"
                >
                  {readAloud ? <Volume2 size={14} /> : <VolumeX size={14} />} Read aloud
                </button>
              )}
            </div>
            <p className="text-muted interview-provenance">
              {current.question_category} · {current.difficulty} · source: {current.provenance}
            </p>
            {whyCurrent && <p className="interview-why">Why this question: {whyCurrent}</p>}
            {clarifications.map((c, i) => (
              <div key={`c-${i}`} className="interview-clarification">
                {c.request_text && <div className="text-muted">You asked: {c.request_text}</div>}
                <div>
                  <HelpCircle size={14} /> {c.response_text}
                </div>
              </div>
            ))}

            {current.status === "asked" ? (
              <>
                <div className="answer-mode" role="tablist" aria-label="Answer mode">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={answerMode === "text"}
                    className={answerMode === "text" ? "answer-mode-tab active" : "answer-mode-tab"}
                    onClick={() => setAnswerMode("text")}
                  >
                    <Keyboard size={14} /> Type
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={answerMode === "voice"}
                    className={answerMode === "voice" ? "answer-mode-tab active" : "answer-mode-tab"}
                    onClick={() => setAnswerMode("voice")}
                  >
                    <Mic size={14} /> Speak
                  </button>
                </div>
                {answerMode === "voice" ? (
                  <VoiceAnswer
                    interviewId={interview.interview_id}
                    turnId={current.turn_id}
                    busy={busy}
                    onRecordingStart={() => tts.current.cancel()}
                    onSubmit={handleSubmitVoice}
                    onSwitchToText={() => setAnswerMode("text")}
                  />
                ) : (
                  <textarea
                    className="form-textarea interview-answer"
                    rows={8}
                    maxLength={MAX_ANSWER_CHARS}
                    value={answerText}
                    onChange={(e) => setAnswerText(e.target.value)}
                    placeholder="Type your answer…"
                    aria-label="Your answer"
                  />
                )}
                {clarifyOpen && (
                  <div className="interview-clarify-form">
                    <input
                      className="form-input"
                      maxLength={MAX_CLARIFY_CHARS}
                      value={clarifyText}
                      onChange={(e) => setClarifyText(e.target.value)}
                      placeholder="What is unclear? (optional)"
                      aria-label="What is unclear"
                    />
                    <button type="button" className="btn-secondary btn-sm" disabled={busy} onClick={handleClarify}>
                      Ask
                    </button>
                  </div>
                )}
                <div className="interview-actions">
                  {answerMode === "text" && (
                    <span className="text-muted">{answerText.length}/{MAX_ANSWER_CHARS}</span>
                  )}
                  {clarifications.length < 2 && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busy}
                      onClick={() => setClarifyOpen((open) => !open)}
                    >
                      <HelpCircle size={16} /> Clarify
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busy}
                    onClick={() => void run(() => api.skipInterviewTurn(interview.interview_id, current.turn_id, interview.version))}
                  >
                    <SkipForward size={16} /> Skip
                  </button>
                  {answerMode === "text" && (
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busy || !answerText.trim()}
                      onClick={handleSubmitAnswer}
                    >
                      {busy ? <Loader2 size={16} className="spinner" /> : <ArrowRight size={16} />} Submit answer
                    </button>
                  )}
                </div>
              </>
            ) : (
              <>
                {current.answer && <AnswerEcho answer={current.answer} />}
                <EvaluationPanel turn={current} onRetry={handleRetry} busy={busy} />
                <div className="interview-actions">
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={busy}
                    onClick={() => void run(() => api.interviewAction(interview.interview_id, "next", interview.version))}
                  >
                    <ArrowRight size={16} /> Continue
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {interview.status === "active" && (
          <div className="interview-footer-actions">
            <button
              type="button"
              className="btn-secondary btn-sm"
              disabled={busy}
              onClick={() => void run(() => api.interviewAction(interview.interview_id, "complete", interview.version))}
            >
              <Flag size={14} /> End now
            </button>
          </div>
        )}
      </div>

      {isFinished && (
        <div className="card">
          <h3 className="card-title">Summary</h3>
          <p className="card-description">
            {answeredTurns.length} answered,{" "}
            {interview.turns.filter((t) => t.status === "skipped").length} skipped.
            {interview.pending_evaluations > 0 && " Some feedback is still being prepared."}
            {lastDecision?.action === "end" && ` Ended: ${lastDecision.reason}`}
          </p>
          <CoverageTable coverage={interview.coverage ?? []} />
          {interview.turns.map((t) => (
            <div key={t.turn_id} className="interview-summary-turn">
              <p className="interview-question-text">
                {t.turn_index + 1}. {t.question_text}{" "}
                {t.turn_kind && t.turn_kind !== "question" && (
                  <span className="badge-subtle">{TURN_KIND_LABEL[t.turn_kind] ?? t.turn_kind}</span>
                )}{" "}
                <span className="badge-subtle">{t.status}</span>
              </p>
              {t.answer && <AnswerEcho answer={t.answer} />}
              <EvaluationPanel turn={t} onRetry={handleRetry} busy={busy} />
            </div>
          ))}
        </div>
      )}

      <button type="button" className="btn-secondary" onClick={resetToSetup}>
        New interview
      </button>
    </div>
  );
};
