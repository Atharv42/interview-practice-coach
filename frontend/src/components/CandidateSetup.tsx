import React, { useCallback, useEffect, useState } from "react";
import { Briefcase, FileText, Loader2, Save, Trash2, Upload, User } from "lucide-react";
import { api } from "../services/api";
import { QuestionStudio } from "./QuestionStudio";
import { ResumeReview } from "./ResumeReview";
import {
  CandidateProfile,
  JobContext,
  JobContextInput,
  ResumeDetail,
  ResumeSummary,
  Seniority,
} from "../types";

const SENIORITY: { value: Seniority | ""; label: string }[] = [
  { value: "", label: "Not specified" },
  { value: "junior", label: "Junior" },
  { value: "mid", label: "Mid" },
  { value: "senior", label: "Senior" },
  { value: "staff", label: "Staff" },
];

const SkillList: React.FC<{ title: string; items: string[] }> = ({ title, items }) =>
  items.length ? (
    <div className="jd-block">
      <div className="form-label">{title}</div>
      <div className="chip-row">
        {items.map((s) => (
          <span key={s} className="chip">{s}</span>
        ))}
      </div>
    </div>
  ) : null;

const JobContextCard: React.FC<{ context: JobContext; onDelete: () => void; busy: boolean }> = ({
  context,
  onDelete,
  busy,
}) => {
  const p = context.parsed;
  return (
    <div className="jd-card">
      <div className="resume-review-header">
        <div>
          <strong>{context.role_title}</strong>
          {context.company_name && <span className="text-muted"> at {context.company_name}</span>}{" "}
          {context.effective_seniority && <span className="badge-subtle">{context.effective_seniority}</span>}
        </div>
        <button type="button" className="btn-secondary btn-sm" disabled={busy} onClick={onDelete}>
          <Trash2 size={14} /> Delete
        </button>
      </div>
      {p.responsibilities.length > 0 && (
        <div className="jd-block">
          <div className="form-label">Responsibilities</div>
          <ul className="interview-list">
            {p.responsibilities.slice(0, 8).map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </div>
      )}
      <SkillList title="Required skills" items={p.required_skills} />
      <SkillList title="Preferred skills" items={p.preferred_skills} />
      <SkillList title="Other skills mentioned" items={p.mentioned_skills} />
      {p.years_required != null && <p className="text-muted">Asks for {p.years_required}+ years.</p>}
      {p.company_facts.length > 0 && (
        <div className="jd-block">
          <div className="form-label">Company information</div>
          <ul className="interview-list">
            {p.company_facts.map((f, i) => (
              <li key={i}>
                {f.text}{" "}
                <span className="badge-subtle">
                  {f.source === "user_notes" ? "your note" : "from JD"} · unverified
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
};

export const CandidateSetup: React.FC = () => {
  const [profile, setProfile] = useState<CandidateProfile | null>(null);
  const [resumes, setResumes] = useState<ResumeSummary[]>([]);
  const [contexts, setContexts] = useState<JobContext[]>([]);
  const [selectedResume, setSelectedResume] = useState<ResumeDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [displayName, setDisplayName] = useState("");
  const [targetRole, setTargetRole] = useState("");
  const [years, setYears] = useState("");
  const [skills, setSkills] = useState("");

  const [file, setFile] = useState<File | null>(null);
  const [useAi, setUseAi] = useState(false);

  const [jc, setJc] = useState<JobContextInput>({ role_title: "" });

  const run = async (action: () => Promise<void>, success?: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
      if (success) setNotice(success);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  };

  const applyProfile = (p: CandidateProfile) => {
    setProfile(p);
    setDisplayName(p.display_name ?? "");
    setTargetRole(p.target_role ?? "");
    setYears(p.years_experience != null ? String(p.years_experience) : "");
    setSkills(p.skills.join(", "));
  };

  const reload = useCallback(async () => {
    const [p, r, c] = await Promise.all([api.getProfile(), api.listResumes(), api.listJobContexts()]);
    applyProfile(p);
    setResumes(r);
    setContexts(c);
  }, []);

  useEffect(() => {
    void run(reload);
  }, [reload]);

  const saveProfile = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const yearsNumber = years.trim() === "" ? null : Number(years);
      applyProfile(
        await api.updateProfile({
          display_name: displayName.trim() || null,
          target_role: targetRole.trim() || null,
          years_experience: yearsNumber != null && !Number.isNaN(yearsNumber) ? yearsNumber : null,
          skills: skills.split(",").map((s) => s.trim()).filter(Boolean),
        })
      );
    }, "Profile saved.");
  };

  const setDefault = (patch: { default_resume_id?: string | null; default_job_context_id?: string | null }) =>
    void run(async () => applyProfile(await api.updateProfile(patch)), "Default updated.");

  const upload = (e: React.FormEvent) => {
    e.preventDefault();
    if (!file) return;
    void run(async () => {
      const detail = await api.uploadResume(file, useAi);
      setSelectedResume(detail);
      setFile(null);
      setResumes(await api.listResumes());
      if (!profile?.default_resume_id) applyProfile(await api.updateProfile({ default_resume_id: detail.resume_id }));
    }, "Resume read. Please review the extracted details below.");
  };

  const createContext = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const created = await api.createJobContext({
        role_title: jc.role_title.trim(),
        company_name: jc.company_name?.trim() || null,
        seniority: jc.seniority || null,
        jd_text: jc.jd_text?.trim() || null,
        company_notes: jc.company_notes?.trim() || null,
      });
      setJc({ role_title: "" });
      setContexts([created, ...contexts]);
      if (!profile?.default_job_context_id) {
        applyProfile(await api.updateProfile({ default_job_context_id: created.job_context_id }));
      }
    }, "Job context saved.");
  };

  return (
    <div className="interview-runner">
      {error && <div className="alert-error">{error}</div>}
      {notice && <div className="resume-notice">{notice}</div>}

      <div className="card">
        <div className="card-title-row">
          <User size={20} />
          <h2 className="card-title">Profile</h2>
        </div>
        <form onSubmit={saveProfile}>
          <div className="interview-setup-row">
            <div className="form-group">
              <label className="form-label" htmlFor="pf-name">Name</label>
              <input id="pf-name" className="form-input" value={displayName} maxLength={120} onChange={(e) => setDisplayName(e.target.value)} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="pf-role">Target role</label>
              <input id="pf-role" className="form-input" value={targetRole} maxLength={120} onChange={(e) => setTargetRole(e.target.value)} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="pf-years">Years of experience</label>
              <input id="pf-years" type="number" min={0} max={60} step={0.5} className="form-input" value={years} onChange={(e) => setYears(e.target.value)} />
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="pf-skills">Skills you want to be asked about (comma-separated)</label>
            <input id="pf-skills" className="form-input" value={skills} onChange={(e) => setSkills(e.target.value)} />
          </div>
          <button type="submit" className="btn-primary" disabled={busy}>
            <Save size={16} /> Save profile
          </button>
        </form>
        {profile && profile.skill_sources.length > 0 && (
          <div className="jd-block">
            <div className="form-label">Your skills and where they come from</div>
            <div className="chip-row">
              {profile.skill_sources.map((s) => (
                <span key={s.name} className={`chip ${s.declared ? "chip-declared" : ""}`}
                  title={[s.declared ? "you listed it" : "", s.from_resume ? `in resume (${s.resume_provenance})` : ""].filter(Boolean).join("; ")}>
                  {s.name}
                  {s.declared && s.from_resume ? " ✓" : ""}
                </span>
              ))}
            </div>
            <p className="text-muted resume-note">Skills marked ✓ are both listed by you and found in your default resume.</p>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-title-row">
          <FileText size={20} />
          <h2 className="card-title">Resume</h2>
        </div>
        <form onSubmit={upload} className="resume-upload">
          <input
            type="file"
            accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            aria-label="Resume file"
          />
          <label className="inline-check">
            <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} /> Also structure with AI
          </label>
          <button type="submit" className="btn-primary" disabled={busy || !file}>
            {busy ? <Loader2 size={16} className="spinner" /> : <Upload size={16} />} Upload
          </button>
        </form>
        <p className="text-muted resume-note">PDF, DOCX or TXT, up to 5 MB. Scanned images cannot be read.</p>
        {resumes.length > 0 && (
          <ul className="interview-recent">
            {resumes.map((r) => (
              <li key={r.resume_id}>
                <button type="button" className="btn-secondary btn-sm" disabled={busy}
                  onClick={() => void run(async () => setSelectedResume(await api.getResume(r.resume_id)))}>
                  {r.filename}
                </button>
                <span className="text-muted"> {new Date(r.created_at).toLocaleDateString()}</span>{" "}
                {profile?.default_resume_id === r.resume_id ? (
                  <span className="badge-subtle">default</span>
                ) : (
                  <button type="button" className="link-btn" disabled={busy} onClick={() => setDefault({ default_resume_id: r.resume_id })}>
                    make default
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        {selectedResume && (
          <ResumeReview
            resume={selectedResume}
            onChange={setSelectedResume}
            onDeleted={(id) => {
              setSelectedResume(null);
              setResumes(resumes.filter((r) => r.resume_id !== id));
              void run(async () => applyProfile(await api.getProfile()), "Resume deleted.");
            }}
          />
        )}
      </div>

      <div className="card">
        <div className="card-title-row">
          <Briefcase size={20} />
          <h2 className="card-title">Target job</h2>
        </div>
        <form onSubmit={createContext}>
          <div className="interview-setup-row">
            <div className="form-group">
              <label className="form-label" htmlFor="jc-role">Role *</label>
              <input id="jc-role" className="form-input" required minLength={2} maxLength={120} value={jc.role_title}
                onChange={(e) => setJc({ ...jc, role_title: e.target.value })} placeholder="e.g. Senior Backend Engineer" />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="jc-company">Company</label>
              <input id="jc-company" className="form-input" maxLength={120} value={jc.company_name ?? ""}
                onChange={(e) => setJc({ ...jc, company_name: e.target.value })} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="jc-level">Level</label>
              <select id="jc-level" className="form-select" value={jc.seniority ?? ""}
                onChange={(e) => setJc({ ...jc, seniority: (e.target.value || null) as Seniority | null })}>
                {SENIORITY.map((s) => (
                  <option key={s.label} value={s.value}>{s.label}</option>
                ))}
              </select>
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="jc-jd">Job description (optional)</label>
            <textarea id="jc-jd" className="form-textarea" rows={6} value={jc.jd_text ?? ""}
              onChange={(e) => setJc({ ...jc, jd_text: e.target.value })} placeholder="Paste the job description" />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="jc-notes">What you know about the company (optional)</label>
            <textarea id="jc-notes" className="form-textarea" rows={2} maxLength={2000} value={jc.company_notes ?? ""}
              onChange={(e) => setJc({ ...jc, company_notes: e.target.value })} />
          </div>
          <button type="submit" className="btn-primary" disabled={busy || jc.role_title.trim().length < 2}>
            <Save size={16} /> Save target job
          </button>
        </form>
        {contexts.map((c) => (
          <div key={c.job_context_id}>
            <JobContextCard
              context={c}
              busy={busy}
              onDelete={() =>
                void run(async () => {
                  await api.deleteJobContext(c.job_context_id);
                  setContexts(contexts.filter((x) => x.job_context_id !== c.job_context_id));
                  applyProfile(await api.getProfile());
                })
              }
            />
            {profile?.default_job_context_id === c.job_context_id ? (
              <span className="badge-subtle">default for new interviews</span>
            ) : (
              <button type="button" className="link-btn" disabled={busy} onClick={() => setDefault({ default_job_context_id: c.job_context_id })}>
                make default
              </button>
            )}
          </div>
        ))}
      </div>

      <QuestionStudio
        contexts={contexts}
        resumes={resumes}
        defaultJobContextId={profile?.default_job_context_id}
        defaultResumeId={profile?.default_resume_id}
      />
    </div>
  );
};
