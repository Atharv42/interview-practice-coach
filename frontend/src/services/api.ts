/**
 * HTTP client communicating with Interview Practice Coach FastAPI backend.
 */

import {
  AccessStatusResponse,
  AccessVerifyResponse,
  AnalyticsDashboardResponse,
  AudioAnalysisResponse,
  AuthTokenResponse,
  DemoOverviewResponse,
  HealthResponse,
  SessionCreateRequest,
  SessionDeleteResponse,
  SessionDetailResponse,
  SessionListResponse,
  VisualAnalysisResponse,
  CoachingEvaluationRequest,
  CoachingEvaluationResponse,
  CategorySummary,
  CustomTrackRequest,
  InterviewQuestion,
  MockTrackDefinition,
  MockTrackListResponse,
  QuestionListResponse,
  CreateInterviewRequest,
  InterviewDecision,
  InterviewDetail,
  InterviewEvaluation,
  InterviewListResponse,
  SubmitAnswerResponse,
  VoiceTranscription,
  PresentationAssessment,
  PresentationConsent,
  PresentationContext,
  PresentationPolicy,
  PresentationSubmission,
  CandidateProfile,
  FieldCorrection,
  JobContext,
  JobContextInput,
  ProfileUpdate,
  ResumeDetail,
  ResumeSummary,
  BankQuestion,
  GenerateQuestionsRequest,
  GenerateQuestionsResponse,
  QuestionLifecycle,
} from "../types";

const BETA_TOKEN_STORAGE_KEY = "ipc_beta_access_token";
const AUTH_MODE_STORAGE_KEY = "ipc_auth_mode";
const AUTH_EMAIL_STORAGE_KEY = "ipc_auth_email";

function normalizeBaseUrl(raw?: string): string {
  return (raw ?? "").trim().replace(/\/+$/, "");
}

const API_BASE = normalizeBaseUrl(import.meta.env.VITE_API_BASE_URL);
const CONFIGURED_WS_BASE = normalizeBaseUrl(
  import.meta.env.VITE_WS_BASE_URL || import.meta.env.VITE_WS_URL
);

export function getStoredAuthToken(): string {
  if (typeof window !== "undefined") {
    const stored = window.sessionStorage.getItem(BETA_TOKEN_STORAGE_KEY);
    if (stored && stored.trim()) {
      return stored.trim();
    }
  }
  return "";
}

export function getStoredAuthMode(): "bearer" | "beta_key" {
  if (typeof window !== "undefined") {
    const mode = window.sessionStorage.getItem(AUTH_MODE_STORAGE_KEY);
    if (mode === "bearer" || mode === "beta_key") {
      return mode;
    }
  }
  return "bearer";
}

export function getStoredAuthEmail(): string {
  if (typeof window !== "undefined") {
    return window.sessionStorage.getItem(AUTH_EMAIL_STORAGE_KEY) || "";
  }
  return "";
}

export function setAuthSession(
  token: string,
  mode: "bearer" | "beta_key",
  email?: string
): void {
  if (typeof window !== "undefined") {
    window.sessionStorage.setItem(BETA_TOKEN_STORAGE_KEY, token.trim());
    window.sessionStorage.setItem(AUTH_MODE_STORAGE_KEY, mode);
    if (email) {
      window.sessionStorage.setItem(AUTH_EMAIL_STORAGE_KEY, email);
    } else {
      window.sessionStorage.removeItem(AUTH_EMAIL_STORAGE_KEY);
    }
  }
}

export function clearAuthSession(): void {
  if (typeof window !== "undefined") {
    window.sessionStorage.removeItem(BETA_TOKEN_STORAGE_KEY);
    window.sessionStorage.removeItem(AUTH_MODE_STORAGE_KEY);
    window.sessionStorage.removeItem(AUTH_EMAIL_STORAGE_KEY);
  }
}

function buildAuthHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...(extra ?? {}) };
  const token = getStoredAuthToken();
  if (token) {
    if (getStoredAuthMode() === "beta_key") {
      headers["X-Beta-Access-Key"] = token;
    } else {
      headers["Authorization"] = `Bearer ${token}`;
    }
  }
  return headers;
}

/** Error from the API, with the machine-readable code when the server sent one. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string | null = null
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function handleResponse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    if (res.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent("ipc:unauthorized"));
    }
    let errorMessage = `HTTP ${res.status}: ${res.statusText}`;
    let errorCode: string | null = null;
    try {
      const errorJson = await res.json();
      if (typeof errorJson.detail?.code === "string") {
        errorCode = errorJson.detail.code;
      }
      if (errorJson.detail) {
        errorMessage = typeof errorJson.detail === "string"
          ? errorJson.detail
          : typeof errorJson.detail?.message === "string"
            ? errorJson.detail.message
            : JSON.stringify(errorJson.detail);
      } else if (errorJson.error) {
        errorMessage = `${errorJson.error}: ${errorJson.detail || ""}`;
      }
    } catch {
      // Non-JSON error
    }
    throw new ApiError(errorMessage, res.status, errorCode);
  }
  return res.json() as Promise<T>;
}

export const api = {
  /**
   * Health check probe
   */
  async checkHealth(): Promise<HealthResponse> {
    const res = await fetch(`${API_BASE}/health`);
    return handleResponse<HealthResponse>(res);
  },

  /**
   * Check whether staging/beta access protection is enabled
   */
  async getAccessStatus(): Promise<AccessStatusResponse> {
    const res = await fetch(`${API_BASE}/api/v1/auth/status`);
    return handleResponse<AccessStatusResponse>(res);
  },

  /**
   * Register an isolated beta user account
   */
  async registerAccount(
    email: string,
    password: string,
    inviteCode?: string
  ): Promise<AuthTokenResponse> {
    const res = await fetch(`${API_BASE}/api/v1/auth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: email.trim(),
        password,
        invite_code: inviteCode?.trim() || undefined,
      }),
    });
    return handleResponse<AuthTokenResponse>(res);
  },

  /**
   * Sign in to an isolated beta account
   */
  async loginAccount(email: string, password: string): Promise<AuthTokenResponse> {
    const res = await fetch(`${API_BASE}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: email.trim(), password }),
    });
    return handleResponse<AuthTokenResponse>(res);
  },

  /**
   * Verify an active bearer token or beta access key
   */
  async verifyAccessToken(
    token: string,
    mode: "bearer" | "beta_key" = "beta_key"
  ): Promise<AccessVerifyResponse> {
    const headers: Record<string, string> =
      mode === "beta_key"
        ? { "X-Beta-Access-Key": token.trim() }
        : { Authorization: `Bearer ${token.trim()}` };
    const res = await fetch(`${API_BASE}/api/v1/auth/verify`, {
      method: "POST",
      headers,
    });
    return handleResponse<AccessVerifyResponse>(res);
  },

  /**
   * Load read-only Safe Demo Mode preview (no auth required, no private DB access)
   */
  async getDemoOverview(): Promise<DemoOverviewResponse> {
    const res = await fetch(`${API_BASE}/api/v1/demo/overview`);
    return handleResponse<DemoOverviewResponse>(res);
  },

  /**
   * Upload audio recording for transcription and acoustic mechanics analysis
   */
  async analyzeAudio(
    file: File | Blob,
    filename: string = "recording.wav",
    pauseThreshold: number = 0.5,
    language?: string
  ): Promise<AudioAnalysisResponse> {
    const formData = new FormData();
    formData.append("file", file, filename);
    formData.append("pause_threshold", pauseThreshold.toString());
    if (language) {
      formData.append("language", language);
    }

    const res = await fetch(`${API_BASE}/api/v1/audio/analyze`, {
      method: "POST",
      headers: buildAuthHeaders(),
      body: formData,
    });
    return handleResponse<AudioAnalysisResponse>(res);
  },

  /**
   * Analyze client-side extracted visual landmark frames
   */
  async analyzeVisual(
    frames: Array<unknown> = [],
    durationSeconds?: number
  ): Promise<VisualAnalysisResponse> {
    const res = await fetch(`${API_BASE}/api/v1/visual/analyze`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        recording_duration_seconds: durationSeconds,
        frames,
      }),
    });
    return handleResponse<VisualAnalysisResponse>(res);
  },

  /**
   * Persist practice session and metrics to backend SQLite database
   */
  async createSession(payload: SessionCreateRequest): Promise<SessionDetailResponse> {
    const res = await fetch(`${API_BASE}/api/v1/sessions`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    return handleResponse<SessionDetailResponse>(res);
  },

  /**
   * List historical sessions with pagination and ordering
   */
  async listSessions(
    limit: number = 50,
    offset: number = 0,
    order: "asc" | "desc" = "desc"
  ): Promise<SessionListResponse> {
    const params = new URLSearchParams({
      limit: limit.toString(),
      offset: offset.toString(),
      order,
    });
    const res = await fetch(`${API_BASE}/api/v1/sessions?${params}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<SessionListResponse>(res);
  },

  /**
   * Retrieve full session details by ID
   */
  async getSession(sessionId: string): Promise<SessionDetailResponse> {
    const res = await fetch(`${API_BASE}/api/v1/sessions/${encodeURIComponent(sessionId)}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<SessionDetailResponse>(res);
  },

  /**
   * Permanently delete a session and all its cascading records
   */
  async deleteSession(sessionId: string): Promise<SessionDeleteResponse> {
    const res = await fetch(`${API_BASE}/api/v1/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
      headers: buildAuthHeaders(),
    });
    return handleResponse<SessionDeleteResponse>(res);
  },

  /**
   * Compute aggregate 2D PCA, K-Means clustering, and longitudinal trends
   */
  async getAnalyticsSummary(): Promise<AnalyticsDashboardResponse> {
    const res = await fetch(`${API_BASE}/api/v1/sessions/analytics/summary`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<AnalyticsDashboardResponse>(res);
  },

  /**
   * Resolve WebSocket URL from VITE_WS_BASE_URL, VITE_API_BASE_URL, or window.location
   */
  getWebSocketUrl(sessionId?: string): string {
    let wsBase = CONFIGURED_WS_BASE;
    if (!wsBase && API_BASE) {
      if (API_BASE.startsWith("https://")) {
        wsBase = `wss://${API_BASE.slice("https://".length)}`;
      } else if (API_BASE.startsWith("http://")) {
        wsBase = `ws://${API_BASE.slice("http://".length)}`;
      }
    }
    if (!wsBase && typeof window !== "undefined") {
      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      wsBase = `${protocol}//${window.location.host}`;
    }

    const path = `/api/v1/ws/practice${sessionId ? `/${encodeURIComponent(sessionId)}` : ""}`;
    // Credentials are sent in the first WebSocket frame (see getWebSocketAuthMessage), never
    // in the URL, so tokens do not end up in proxy or access logs.
    const qs = getStoredAuthToken() ? "?auth=message" : "";
    return `${wsBase}${path}${qs}`;
  },

  /**
   * First-frame auth message for WebSocket connections opened with getWebSocketUrl().
   * Returns null when no credentials are stored (open local development mode).
   */
  getWebSocketAuthMessage(): string | null {
    const token = getStoredAuthToken();
    return token ? JSON.stringify({ type: "auth", token }) : null;
  },

  /**
   * Revoke every token issued to the signed-in account (server-side logout).
   * Failures are ignored: the local session is cleared regardless.
   */
  async logout(): Promise<void> {
    if (!getStoredAuthToken() || getStoredAuthMode() !== "bearer") {
      return;
    }
    try {
      await fetch(`${API_BASE}/api/v1/auth/logout`, {
        method: "POST",
        headers: buildAuthHeaders(),
      });
    } catch {
      // Network failure: token still expires at its TTL; local session is cleared by caller.
    }
  },

  /**
   * Request comprehensive STAR framework and delivery coaching evaluation
   */
  async getCoachingEvaluation(
    payload: CoachingEvaluationRequest
  ): Promise<CoachingEvaluationResponse> {
    const res = await fetch(`${API_BASE}/api/v1/coaching/evaluate`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    return handleResponse<CoachingEvaluationResponse>(res);
  },

  /**
   * Retrieve AI coaching advice directly for an existing saved session
   */
  async getSessionCoaching(sessionId: string): Promise<CoachingEvaluationResponse> {
    const res = await fetch(`${API_BASE}/api/v1/coaching/sessions/${encodeURIComponent(sessionId)}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<CoachingEvaluationResponse>(res);
  },

  /**
   * List curated interview questions with optional filtering
   */
  async listQuestions(
    category?: string,
    difficulty?: string,
    search?: string
  ): Promise<QuestionListResponse> {
    const params = new URLSearchParams();
    if (category) params.append("category", category);
    if (difficulty) params.append("difficulty", difficulty);
    if (search) params.append("search", search);
    const qs = params.toString();
    const res = await fetch(`${API_BASE}/api/v1/questions${qs ? `?${qs}` : ""}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<QuestionListResponse>(res);
  },

  /**
   * List available question categories and counts
   */
  async listCategories(): Promise<CategorySummary[]> {
    const res = await fetch(`${API_BASE}/api/v1/questions/categories`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<CategorySummary[]>(res);
  },

  /**
   * Get single question by ID
   */
  async getQuestion(questionId: string): Promise<InterviewQuestion> {
    const res = await fetch(`${API_BASE}/api/v1/questions/${encodeURIComponent(questionId)}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<InterviewQuestion>(res);
  },

  /**
   * List pre-configured multi-question mock interview tracks
   */
  async listMockTracks(): Promise<MockTrackListResponse> {
    const res = await fetch(`${API_BASE}/api/v1/questions/tracks/available`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<MockTrackListResponse>(res);
  },

  /**
   * Retrieve a specific mock interview track by ID
   */
  async getMockTrack(trackId: string): Promise<MockTrackDefinition> {
    const res = await fetch(`${API_BASE}/api/v1/questions/tracks/${encodeURIComponent(trackId)}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<MockTrackDefinition>(res);
  },

  /**
   * Create a dynamic custom mock interview track
   */
  async createCustomMockTrack(payload: CustomTrackRequest): Promise<MockTrackDefinition> {
    const res = await fetch(`${API_BASE}/api/v1/questions/tracks/custom`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    return handleResponse<MockTrackDefinition>(res);
  },

  // -------------------------------------------------------------------------
  // v2 interviews (text mode)
  // -------------------------------------------------------------------------

  async createInterview(payload: CreateInterviewRequest): Promise<InterviewDetail> {
    const res = await fetch(`${API_BASE}/api/v2/interviews`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ mode: "text", ...payload }),
    });
    return handleResponse<InterviewDetail>(res);
  },

  async listInterviews(limit = 20): Promise<InterviewListResponse> {
    const res = await fetch(`${API_BASE}/api/v2/interviews?limit=${limit}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<InterviewListResponse>(res);
  },

  async getInterview(interviewId: string): Promise<InterviewDetail> {
    const res = await fetch(`${API_BASE}/api/v2/interviews/${encodeURIComponent(interviewId)}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<InterviewDetail>(res);
  },

  async interviewAction(
    interviewId: string,
    action: "start" | "next" | "complete" | "abandon",
    expectedVersion?: number
  ): Promise<InterviewDetail> {
    const res = await fetch(
      `${API_BASE}/api/v2/interviews/${encodeURIComponent(interviewId)}/${action}`,
      {
        method: "POST",
        headers: buildAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ expected_version: expectedVersion ?? null }),
      }
    );
    return handleResponse<InterviewDetail>(res);
  },

  async skipInterviewTurn(
    interviewId: string,
    turnId: string,
    expectedVersion?: number
  ): Promise<InterviewDetail> {
    const res = await fetch(
      `${API_BASE}/api/v2/interviews/${encodeURIComponent(interviewId)}/turns/${encodeURIComponent(turnId)}/skip`,
      {
        method: "POST",
        headers: buildAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ expected_version: expectedVersion ?? null }),
      }
    );
    return handleResponse<InterviewDetail>(res);
  },

  /**
   * Submit a text answer. The caller supplies a stable idempotency key per attempt so a
   * network retry of the same submission can never create a second answer.
   */
  async submitInterviewAnswer(
    interviewId: string,
    turnId: string,
    answerText: string,
    idempotencyKey: string,
    expectedVersion?: number,
    voiceSessionId?: string | null
  ): Promise<SubmitAnswerResponse> {
    const res = await fetch(
      `${API_BASE}/api/v2/interviews/${encodeURIComponent(interviewId)}/turns/${encodeURIComponent(turnId)}/answer`,
      {
        method: "POST",
        headers: buildAuthHeaders({
          "Content-Type": "application/json",
          "Idempotency-Key": idempotencyKey,
        }),
        body: JSON.stringify({
          answer_text: answerText,
          expected_version: expectedVersion ?? null,
          voice_session_id: voiceSessionId ?? null,
        }),
      }
    );
    return handleResponse<SubmitAnswerResponse>(res);
  },

  /**
   * Upload one recorded voice answer for transcription (turn-based, not streaming). The
   * transcript comes back for the candidate to confirm or correct before submitting it with
   * submitInterviewAnswer(..., voiceSessionId). Errors carry codes: no_speech,
   * transcription_unavailable, answer_too_long, turn_not_open.
   */
  async transcribeVoiceAnswer(
    interviewId: string,
    turnId: string,
    audio: Blob,
    filename = "answer.webm",
    presentation?: PresentationSubmission | null
  ): Promise<VoiceTranscription> {
    const form = new FormData();
    form.append("file", audio, filename);
    form.append("language", "en");
    if (presentation) form.append("presentation", JSON.stringify(presentation));
    const res = await fetch(
      `${API_BASE}/api/v2/interviews/${encodeURIComponent(interviewId)}/turns/${encodeURIComponent(turnId)}/voice`,
      { method: "POST", headers: buildAuthHeaders(), body: form }
    );
    return handleResponse<VoiceTranscription>(res);
  },

  async requestInterviewClarification(
    interviewId: string,
    turnId: string,
    message?: string,
    expectedVersion?: number
  ): Promise<InterviewDetail> {
    const res = await fetch(
      `${API_BASE}/api/v2/interviews/${encodeURIComponent(interviewId)}/turns/${encodeURIComponent(turnId)}/clarify`,
      {
        method: "POST",
        headers: buildAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          message: message?.trim() || null,
          expected_version: expectedVersion ?? null,
        }),
      }
    );
    return handleResponse<InterviewDetail>(res);
  },

  async listInterviewDecisions(interviewId: string): Promise<InterviewDecision[]> {
    const res = await fetch(
      `${API_BASE}/api/v2/interviews/${encodeURIComponent(interviewId)}/decisions`,
      { headers: buildAuthHeaders() }
    );
    return (await handleResponse<{ decisions: InterviewDecision[] }>(res)).decisions;
  },

  async retryInterviewEvaluation(answerId: string): Promise<InterviewEvaluation> {
    const res = await fetch(
      `${API_BASE}/api/v2/interviews/answers/${encodeURIComponent(answerId)}/evaluation/retry`,
      { method: "POST", headers: buildAuthHeaders() }
    );
    return handleResponse<InterviewEvaluation>(res);
  },

  // -------------------------------------------------------------------------
  // v2 job context, resumes, profile (WP4)
  // -------------------------------------------------------------------------

  // ------------------------------------------------------------ presentation (WP9)
  async getPresentationPolicy(): Promise<PresentationPolicy> {
    const res = await fetch(`${API_BASE}/api/v2/presentation/policy`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<PresentationPolicy>(res);
  },

  async grantPresentationConsent(
    policyVersion: string,
    context: PresentationContext,
    interviewId?: string
  ): Promise<PresentationConsent> {
    const res = await fetch(`${API_BASE}/api/v2/presentation/consents`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        policy_version: policyVersion,
        context,
        interview_id: interviewId ?? null,
        accepted: true,
      }),
    });
    return handleResponse<PresentationConsent>(res);
  },

  async withdrawPresentationConsent(consentId: string, erase = false): Promise<void> {
    const res = await fetch(
      `${API_BASE}/api/v2/presentation/consents/${encodeURIComponent(consentId)}?erase=${erase}`,
      { method: "DELETE", headers: buildAuthHeaders() }
    );
    await handleResponse<unknown>(res);
  },

  async attachPresentation(
    sessionId: string,
    submission: PresentationSubmission
  ): Promise<PresentationAssessment> {
    const res = await fetch(
      `${API_BASE}/api/v2/presentation/sessions/${encodeURIComponent(sessionId)}`,
      {
        method: "POST",
        headers: buildAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(submission),
      }
    );
    return handleResponse<PresentationAssessment>(res);
  },

  async listJobContexts(): Promise<JobContext[]> {
    const res = await fetch(`${API_BASE}/api/v2/job-contexts`, { headers: buildAuthHeaders() });
    return (await handleResponse<{ job_contexts: JobContext[] }>(res)).job_contexts;
  },

  async createJobContext(payload: JobContextInput): Promise<JobContext> {
    const res = await fetch(`${API_BASE}/api/v2/job-contexts`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    return handleResponse<JobContext>(res);
  },

  async deleteJobContext(jobContextId: string): Promise<void> {
    const res = await fetch(
      `${API_BASE}/api/v2/job-contexts/${encodeURIComponent(jobContextId)}`,
      { method: "DELETE", headers: buildAuthHeaders() }
    );
    if (!res.ok) await handleResponse<unknown>(res);
  },

  async listResumes(): Promise<ResumeSummary[]> {
    const res = await fetch(`${API_BASE}/api/v2/resumes`, { headers: buildAuthHeaders() });
    return (await handleResponse<{ resumes: ResumeSummary[] }>(res)).resumes;
  },

  async uploadResume(file: File, useAi: boolean): Promise<ResumeDetail> {
    const formData = new FormData();
    formData.append("file", file);
    const res = await fetch(`${API_BASE}/api/v2/resumes?use_ai=${useAi ? "true" : "false"}`, {
      method: "POST",
      headers: buildAuthHeaders(),
      body: formData,
    });
    return handleResponse<ResumeDetail>(res);
  },

  async getResume(resumeId: string): Promise<ResumeDetail> {
    const res = await fetch(`${API_BASE}/api/v2/resumes/${encodeURIComponent(resumeId)}`, {
      headers: buildAuthHeaders(),
    });
    return handleResponse<ResumeDetail>(res);
  },

  async correctResume(resumeId: string, corrections: FieldCorrection[]): Promise<ResumeDetail> {
    const res = await fetch(`${API_BASE}/api/v2/resumes/${encodeURIComponent(resumeId)}/fields`, {
      method: "PATCH",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ corrections }),
    });
    return handleResponse<ResumeDetail>(res);
  },

  async reparseResume(resumeId: string, useAi: boolean): Promise<ResumeDetail> {
    const res = await fetch(
      `${API_BASE}/api/v2/resumes/${encodeURIComponent(resumeId)}/reparse?use_ai=${useAi ? "true" : "false"}`,
      { method: "POST", headers: buildAuthHeaders() }
    );
    return handleResponse<ResumeDetail>(res);
  },

  async deleteResume(resumeId: string): Promise<void> {
    const res = await fetch(`${API_BASE}/api/v2/resumes/${encodeURIComponent(resumeId)}`, {
      method: "DELETE",
      headers: buildAuthHeaders(),
    });
    if (!res.ok) await handleResponse<unknown>(res);
  },

  async getProfile(): Promise<CandidateProfile> {
    const res = await fetch(`${API_BASE}/api/v2/profile`, { headers: buildAuthHeaders() });
    return handleResponse<CandidateProfile>(res);
  },

  async updateProfile(payload: ProfileUpdate): Promise<CandidateProfile> {
    const res = await fetch(`${API_BASE}/api/v2/profile`, {
      method: "PATCH",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    return handleResponse<CandidateProfile>(res);
  },

  async listBankQuestions(params: Record<string, string | boolean> = {}): Promise<BankQuestion[]> {
    const query = new URLSearchParams(
      Object.entries(params).map(([k, v]) => [k, String(v)])
    ).toString();
    const res = await fetch(`${API_BASE}/api/v2/questions${query ? `?${query}` : ""}`, {
      headers: buildAuthHeaders(),
    });
    return (await handleResponse<{ questions: BankQuestion[] }>(res)).questions;
  },

  async generateQuestions(payload: GenerateQuestionsRequest): Promise<GenerateQuestionsResponse> {
    const res = await fetch(`${API_BASE}/api/v2/questions/generate`, {
      method: "POST",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    return handleResponse<GenerateQuestionsResponse>(res);
  },

  async setQuestionLifecycle(questionId: string, lifecycle: QuestionLifecycle): Promise<BankQuestion> {
    const res = await fetch(`${API_BASE}/api/v2/questions/${encodeURIComponent(questionId)}`, {
      method: "PATCH",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ lifecycle }),
    });
    return handleResponse<BankQuestion>(res);
  },
};


