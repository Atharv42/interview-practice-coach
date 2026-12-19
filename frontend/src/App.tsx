import React, { useState, useEffect, useCallback } from "react";
import { AlertCircle, Lock, ShieldAlert, Loader2, Eye, RefreshCw, Sparkles } from "lucide-react";
import { Navbar, AppTab } from "./components/Navbar";
import { InterviewRunner } from "./components/InterviewRunner";
import { CandidateSetup } from "./components/CandidateSetup";
import { RecordingStudio } from "./components/RecordingStudio";
import { MockInterviewStudio } from "./components/MockInterviewStudio";
import { SessionDetailView } from "./components/SessionDetailView";
import { SessionHistory } from "./components/SessionHistory";
import { AnalyticsDashboard } from "./components/AnalyticsDashboard";
import { AccessStatusResponse, DemoOverviewResponse, SessionDetailResponse } from "./types";
import {
  api,
  clearAuthSession,
  getStoredAuthEmail,
  getStoredAuthMode,
  getStoredAuthToken,
  setAuthSession,
} from "./services/api";
import "./App.css";

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<AppTab>("studio");
  const [selectedSession, setSelectedSession] = useState<SessionDetailResponse | null>(null);
  const [isLoadingSession, setIsLoadingSession] = useState(false);
  const [sessionLoadError, setSessionLoadError] = useState<string | null>(null);
  const [isBackendHealthy, setIsBackendHealthy] = useState<boolean | null>(null);
  const [isRetryingHealth, setIsRetryingHealth] = useState<boolean>(false);

  // Isolated beta auth state
  const [accessStatus, setAccessStatus] = useState<AccessStatusResponse | null>(null);
  const [isUnlocked, setIsUnlocked] = useState<boolean>(false);
  const [authTab, setAuthTab] = useState<"login" | "register" | "beta_key">("login");
  const [emailInput, setEmailInput] = useState<string>("");
  const [passwordInput, setPasswordInput] = useState<string>("");
  const [inviteCodeInput, setInviteCodeInput] = useState<string>("");
  const [betaKeyInput, setBetaKeyInput] = useState<string>("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [isSubmittingAuth, setIsSubmittingAuth] = useState<boolean>(false);

  // Safe Read-Only Demo Mode state
  const [demoData, setDemoData] = useState<DemoOverviewResponse | null>(null);
  const [isLoadingDemo, setIsLoadingDemo] = useState<boolean>(false);

  const checkConnection = useCallback(async () => {
    try {
      const [health, access] = await Promise.all([
        api.checkHealth(),
        api.getAccessStatus().catch(() => null),
      ]);
      setIsBackendHealthy(health.status === "healthy");
      if (access) {
        setAccessStatus(access);
        if (!access.auth_required) {
          setIsUnlocked(true);
        } else {
          const existingToken = getStoredAuthToken();
          if (existingToken) {
            try {
              await api.verifyAccessToken(existingToken, getStoredAuthMode());
              setIsUnlocked(true);
            } catch {
              clearAuthSession();
              setIsUnlocked(false);
            }
          } else {
            setIsUnlocked(false);
          }
        }
      } else {
        setIsUnlocked(!health.auth_required);
      }
    } catch {
      setIsBackendHealthy(false);
    }
  }, []);

  useEffect(() => {
    checkConnection();
    const interval = setInterval(checkConnection, 20000);
    const onUnauthorized = () => {
      clearAuthSession();
      setIsUnlocked(false);
      setAuthError("Your session expired or access token is invalid. Please sign in again.");
    };
    window.addEventListener("ipc:unauthorized", onUnauthorized);
    return () => {
      clearInterval(interval);
      window.removeEventListener("ipc:unauthorized", onUnauthorized);
    };
  }, [checkConnection]);

  const handleRetryHealth = async () => {
    setIsRetryingHealth(true);
    await checkConnection();
    setIsRetryingHealth(false);
  };

  const handleAccountSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    setIsSubmittingAuth(true);
    try {
      if (authTab === "register") {
        const res = await api.registerAccount(emailInput, passwordInput, inviteCodeInput);
        setAuthSession(res.access_token, "bearer", res.email);
      } else {
        const res = await api.loginAccount(emailInput, passwordInput);
        setAuthSession(res.access_token, "bearer", res.email);
      }
      setPasswordInput("");
      setInviteCodeInput("");
      setDemoData(null);
      setIsUnlocked(true);
    } catch (err: unknown) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setIsSubmittingAuth(false);
    }
  };

  const handleBetaKeySubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!betaKeyInput.trim()) return;
    setIsSubmittingAuth(true);
    setAuthError(null);
    try {
      await api.verifyAccessToken(betaKeyInput.trim(), "beta_key");
      setAuthSession(betaKeyInput.trim(), "beta_key");
      setBetaKeyInput("");
      setDemoData(null);
      setIsUnlocked(true);
    } catch (err: unknown) {
      setAuthError(err instanceof Error ? err.message : "Invalid beta access token.");
    } finally {
      setIsSubmittingAuth(false);
    }
  };

  const handleStartSafeDemo = async () => {
    setIsLoadingDemo(true);
    setAuthError(null);
    try {
      const demo = await api.getDemoOverview();
      setDemoData(demo);
    } catch (err: unknown) {
      setAuthError(
        `Could not load Safe Demo Mode: ${err instanceof Error ? err.message : String(err)}`
      );
    } finally {
      setIsLoadingDemo(false);
    }
  };

  const handleLockSession = () => {
    void api.logout();
    clearAuthSession();
    setSelectedSession(null);
    setDemoData(null);
    setIsUnlocked(false);
  };

  const handleSessionCreated = (session: SessionDetailResponse) => {
    setSessionLoadError(null);
    setSelectedSession(session);
  };

  const handleSelectSession = async (sessionId: string) => {
    setIsLoadingSession(true);
    setSessionLoadError(null);
    try {
      const detail = await api.getSession(sessionId);
      setSelectedSession(detail);
    } catch (err: unknown) {
      setSessionLoadError(
        `Could not load session details: ${err instanceof Error ? err.message : String(err)}`
      );
    } finally {
      setIsLoadingSession(false);
    }
  };

  const handleBackToStudio = () => {
    setSelectedSession(null);
    setSessionLoadError(null);
  };

  const handleSessionDeleted = () => {
    setSelectedSession(null);
    setActiveTab("history");
  };

  const showAccessGate =
    !demoData &&
    isBackendHealthy !== false &&
    accessStatus?.auth_required === true &&
    !isUnlocked;

  const activeEmail = getStoredAuthEmail();

  return (
    <div className="app-shell">
      <Navbar
        activeTab={activeTab}
        setActiveTab={(tab) => {
          setSelectedSession(null);
          setSessionLoadError(null);
          setActiveTab(tab);
        }}
        isBackendHealthy={isBackendHealthy}
        showLockButton={Boolean((accessStatus?.auth_required && isUnlocked) || demoData)}
        onLock={handleLockSession}
      />

      <main className="main-content">
        {/* Beta & Privacy Transparency Banner */}
        <div className="beta-notice-banner">
          <ShieldAlert size={16} style={{ flexShrink: 0, marginTop: "2px" }} />
          <div>
            <strong>Beta Deployment Notice:</strong> Speech delivery analysis uses configured
            transcription ({accessStatus?.transcription_mode === "external_api" ? "External Whisper API" : "Local faster-whisper"}).
            Presentation feedback (camera) is optional, off by default and runs in your browser
            only after you consent; it never uses eye contact and never changes answer scores. Coaching uses rule-based heuristics unless an optional
            AI provider is configured.{" "}
            {activeEmail
              ? `Signed in to isolated workspace: ${activeEmail}.`
              : accessStatus?.auth_required
              ? "Private endpoints require authentication."
              : "Running in unauthenticated local mode."}
          </div>
        </div>

        {isBackendHealthy === false && (
          <div className="alert-error" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
              <AlertCircle size={20} />
              <div>
                Backend API is unreachable or waking up from Render Free idle sleep (cold starts
                typically take 30–50 seconds).
              </div>
            </div>
            <button
              type="button"
              className="btn-secondary btn-sm"
              onClick={handleRetryHealth}
              disabled={isRetryingHealth}
            >
              <RefreshCw size={14} className={isRetryingHealth ? "spinner" : ""} />
              <span>{isRetryingHealth ? "Checking..." : "Retry Backend"}</span>
            </button>
          </div>
        )}

        {sessionLoadError && (
          <div className="alert-error">
            <AlertCircle size={20} />
            <div>{sessionLoadError}</div>
          </div>
        )}

        {isLoadingSession ? (
          <div className="loading-state">
            <Loader2 size={36} className="spinner icon-primary" />
            <p>Loading practice session details...</p>
          </div>
        ) : demoData ? (
          <div className="demo-mode-container">
            <div className="card demo-banner-card">
              <div className="demo-banner-row">
                <div className="card-title-row">
                  <Sparkles size={20} className="icon-primary" />
                  <div>
                    <h2 className="card-title">Safe Demo Mode (Read-Only Preview)</h2>
                    <p className="text-muted" style={{ fontSize: "0.85rem" }}>
                      {demoData.notice}
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  onClick={() => setDemoData(null)}
                >
                  Exit Demo &amp; Sign In
                </button>
              </div>
            </div>

            <div className="card">
              <div className="card-header">
                <h3 className="card-title">Sample Session &amp; Heuristic Coaching</h3>
                <span className="badge-primary">Synthetic Sample</span>
              </div>
              <p className="detail-notes" style={{ marginBottom: "10px" }}>
                <strong>Prompt:</strong> {demoData.sample_session.title}
              </p>
              <div className="metrics-grid">
                <div className="card metric-card">
                  <span className="metric-title">Speaking Pace</span>
                  <div className="metric-primary-value">
                    {Math.round(demoData.sample_session.audio_metrics?.words_per_minute || 0)} WPM
                  </div>
                </div>
                <div className="card metric-card">
                  <span className="metric-title">STAR Alignment (Rule-Based)</span>
                  <div className="metric-primary-value">
                    {demoData.sample_coaching.star_analysis.overall_star_score.toFixed(0)} / 100
                  </div>
                </div>
                <div className="card metric-card">
                  <span className="metric-title">Clarity Score (Heuristic)</span>
                  <div className="metric-primary-value">
                    {demoData.sample_coaching.clarity.score} / 100
                  </div>
                </div>
              </div>
              <p className="transcript-text" style={{ marginBottom: "10px" }}>
                &ldquo;{demoData.sample_session.transcript}&rdquo;
              </p>
              <p className="text-muted" style={{ fontSize: "0.8rem" }}>
                {demoData.sample_coaching.ethical_disclaimer}
              </p>
            </div>
          </div>
        ) : showAccessGate ? (
          <div className="card auth-gate-card">
            <div className="auth-gate-header">
              <div className="brand-icon">
                <Lock size={20} />
              </div>
              <div>
                <h2>Beta Workspace Sign In</h2>
                <p className="text-muted">
                  Each account accesses only its own private sessions and analytics.
                </p>
              </div>
            </div>

            {!accessStatus?.access_configured && (
              <div className="alert-error">
                <AlertCircle size={18} />
                <div>
                  Server is missing <code>AUTH_SECRET</code> or <code>BETA_ACCESS_TOKEN</code>.
                  Contact the deployment administrator.
                </div>
              </div>
            )}

            {authError && (
              <div className="alert-error">
                <AlertCircle size={18} />
                <div>{authError}</div>
              </div>
            )}

            <div className="mode-toggle" style={{ marginBottom: "14px" }}>
              <button
                type="button"
                className={`mode-btn ${authTab === "login" ? "active" : ""}`}
                onClick={() => {
                  setAuthTab("login");
                  setAuthError(null);
                }}
              >
                Sign In
              </button>
              <button
                type="button"
                className={`mode-btn ${authTab === "register" ? "active" : ""}`}
                onClick={() => {
                  setAuthTab("register");
                  setAuthError(null);
                }}
              >
                Create Account
              </button>
              <button
                type="button"
                className={`mode-btn ${authTab === "beta_key" ? "active" : ""}`}
                onClick={() => {
                  setAuthTab("beta_key");
                  setAuthError(null);
                }}
              >
                Beta Key
              </button>
            </div>

            {authTab === "beta_key" ? (
              <form onSubmit={handleBetaKeySubmit} className="auth-gate-form">
                <label className="form-label" htmlFor="beta-token-input">
                  Admin Beta Access Key
                </label>
                <input
                  id="beta-token-input"
                  type="password"
                  className="form-input"
                  placeholder="Enter admin beta token..."
                  value={betaKeyInput}
                  onChange={(e) => setBetaKeyInput(e.target.value)}
                  disabled={isSubmittingAuth || !accessStatus?.access_configured}
                  autoComplete="current-password"
                />
                <button
                  type="submit"
                  className="btn-primary"
                  disabled={
                    isSubmittingAuth || !betaKeyInput.trim() || !accessStatus?.access_configured
                  }
                >
                  {isSubmittingAuth ? "Verifying..." : "Unlock Admin Beta Workspace"}
                </button>
              </form>
            ) : (
              <form onSubmit={handleAccountSubmit} className="auth-gate-form">
                <div>
                  <label className="form-label" htmlFor="auth-email-input">
                    Email
                  </label>
                  <input
                    id="auth-email-input"
                    type="email"
                    className="form-input"
                    placeholder="you@example.com"
                    value={emailInput}
                    onChange={(e) => setEmailInput(e.target.value)}
                    required
                    disabled={isSubmittingAuth || !accessStatus?.access_configured}
                    autoComplete="email"
                  />
                </div>
                <div>
                  <label className="form-label" htmlFor="auth-password-input">
                    Password {authTab === "register" ? "(min 8 characters)" : ""}
                  </label>
                  <input
                    id="auth-password-input"
                    type="password"
                    className="form-input"
                    placeholder="••••••••"
                    value={passwordInput}
                    onChange={(e) => setPasswordInput(e.target.value)}
                    minLength={authTab === "register" ? 8 : 1}
                    required
                    disabled={isSubmittingAuth || !accessStatus?.access_configured}
                    autoComplete={authTab === "register" ? "new-password" : "current-password"}
                  />
                </div>
                {authTab === "register" && accessStatus?.invite_code_required && (
                  <div>
                    <label className="form-label" htmlFor="auth-invite-input">
                      Beta Invite Code
                    </label>
                    <input
                      id="auth-invite-input"
                      type="password"
                      className="form-input"
                      placeholder="Required invite token"
                      value={inviteCodeInput}
                      onChange={(e) => setInviteCodeInput(e.target.value)}
                      required
                      disabled={isSubmittingAuth}
                    />
                  </div>
                )}
                <button
                  type="submit"
                  className="btn-primary"
                  disabled={
                    isSubmittingAuth ||
                    !emailInput.trim() ||
                    !passwordInput ||
                    !accessStatus?.access_configured
                  }
                >
                  {isSubmittingAuth
                    ? "Authenticating..."
                    : authTab === "register"
                    ? "Create Isolated Account"
                    : "Sign In"}
                </button>
              </form>
            )}

            {accessStatus?.demo_mode_enabled && (
              <div style={{ marginTop: "16px", paddingTop: "14px", borderTop: "1px solid var(--border)" }}>
                <button
                  type="button"
                  className="btn-secondary"
                  style={{ width: "100%", justifyContent: "center" }}
                  onClick={handleStartSafeDemo}
                  disabled={isLoadingDemo}
                >
                  <Eye size={16} />
                  <span>{isLoadingDemo ? "Loading Sample..." : "Preview Safe Demo Mode (No Account Needed)"}</span>
                </button>
              </div>
            )}

            <p className="auth-gate-footnote">
              Closed Beta Notice: Accounts use signed HMAC tokens for workspace isolation. Do not
              upload sensitive production credentials or confidential company secrets.
            </p>
          </div>
        ) : selectedSession ? (
          <SessionDetailView
            session={selectedSession}
            onBack={handleBackToStudio}
            onSessionDeleted={handleSessionDeleted}
          />
        ) : activeTab === "studio" ? (
          <RecordingStudio onSessionCreated={handleSessionCreated} />
        ) : activeTab === "mock" ? (
          <MockInterviewStudio onSelectSession={handleSelectSession} />
        ) : activeTab === "interview" ? (
          <InterviewRunner />
        ) : activeTab === "profile" ? (
          <CandidateSetup />
        ) : activeTab === "history" ? (
          <SessionHistory
            onSelectSession={handleSelectSession}
            onNavigateToStudio={() => setActiveTab("studio")}
          />
        ) : (
          <AnalyticsDashboard />
        )}
      </main>

      <footer className="footer">
        <div className="footer-container">
          <span>Interview Practice Coach (Beta) &copy; {new Date().getFullYear()}</span>
          <span>Cloudflare Pages + Render Free + Neon PostgreSQL</span>
        </div>
      </footer>
    </div>
  );
};

export default App;
