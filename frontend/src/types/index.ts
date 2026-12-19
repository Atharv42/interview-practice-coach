/**
 * TypeScript data models matching Interview Practice Coach backend schemas.
 */

export interface WordTimestamp {
  word: string;
  start: number;
  end: number;
  probability: number;
}

export interface AudioSegment {
  id: number;
  start: number;
  end: number;
  text: string;
  words: WordTimestamp[];
}

export interface PauseDetail {
  start: number;
  end: number;
  duration: number;
  preceding_word?: string | null;
  following_word?: string | null;
}

export interface AudioMetrics {
  total_duration_seconds: number;
  speaking_duration_seconds: number;
  total_words: number;
  words_per_minute: number;
  articulation_rate_wpm: number;
  filler_words_count: number;
  filler_words_ratio: number;
  filler_words_breakdown: Record<string, number>;
  pause_count: number;
  total_pause_duration_seconds: number;
  average_pause_duration_seconds: number;
  longest_pause_duration_seconds: number;
  pause_threshold_seconds: number;
  pauses: PauseDetail[];
  silence_ratio?: number | null;
  /** contextual_v1: like/so/right counted only in filler positions; lexicon_v0: older rows. */
  filler_detection?: string;
  transcript_confidence?: TranscriptConfidence | null;
  audio_quality?: AudioQuality | null;
  metric_states?: Record<string, MetricState>;
}

export interface MetricState {
  state: "assessed" | "not_assessed";
  reason?: string | null;
}

export interface TranscriptConfidence {
  mean_word_probability: number;
  low_confidence_word_ratio: number;
  low_confidence_threshold: number;
}

export interface AudioQuality {
  clipping_ratio: number;
  peak_dbfs: number;
  rms_dbfs: number;
  noise_floor_dbfs: number;
  estimated_snr_db: number;
  warnings: string[];
}

export interface AudioAnalysisResponse {
  filename: string;
  transcript: string;
  language: string;
  language_probability: number;
  metrics: AudioMetrics;
  segments: AudioSegment[];
  words: WordTimestamp[];
}

export interface VisualMetrics {
  total_duration_seconds: number;
  frames_analyzed: number;
  face_detected_ratio: number;
  /** @deprecated WP9: eye gaze is no longer used for feedback or shown. */
  centered_gaze_ratio: number;
  gaze_distribution: Record<string, number>;
  head_stability_score: number;
  head_movement_variance: number;
  hands_visible_ratio: number;
  hand_gestures_per_minute: number;
  tracking_notes: string[];
  ethical_disclaimer: string;
}

export interface VisualAnalysisResponse {
  status: string;
  metrics: VisualMetrics;
  recommendations: string[];
}

export interface SessionFeatureVector {
  session_id: string;
  session_index: number;
  timestamp_iso?: string | null;
  has_audio: boolean;
  has_visual: boolean;
  words_per_minute: number;
  articulation_rate_wpm: number;
  filler_words_ratio: number;
  average_pause_duration_seconds: number;
  pause_frequency_per_minute: number;
  centered_gaze_ratio: number;
  head_stability_score: number;
  hand_gestures_per_minute: number;
}

export interface PCAProjectionPoint {
  session_id: string;
  session_index: number;
  pca_x: number;
  pca_y: number;
  cluster_id: number;
  cluster_label: string;
}

export interface PCAResult {
  is_fallback: boolean;
  status_message: string;
  explained_variance_ratio: number[];
  feature_loadings: Record<string, Record<string, number>>;
  points: PCAProjectionPoint[];
}

export interface ClusterSummary {
  cluster_id: number;
  cluster_label: string;
  session_count: number;
  centroid_features: Record<string, number>;
  description: string;
}

export interface TrendPoint {
  session_index: number;
  session_id: string;
  timestamp_iso?: string | null;
  words_per_minute: number;
  filler_words_ratio: number;
  average_pause_duration_seconds: number;
  centered_gaze_ratio: number;
  head_stability_score: number;
  hand_gestures_per_minute: number;
}

export interface TrendAnalysis {
  points: TrendPoint[];
  wpm_slope: number;
  filler_ratio_slope: number;
  pace_direction_summary: string;
  filler_direction_summary: string;
}

export interface AnalyticsDashboardResponse {
  total_sessions_analyzed: number;
  pca: PCAResult;
  clusters: ClusterSummary[];
  trends: TrendAnalysis;
  ethical_note: string;
}

export interface SessionSummary {
  session_id: string;
  title?: string | null;
  notes?: string | null;
  created_at: string;
  duration_seconds: number;
  language: string;
  has_audio: boolean;
  has_visual: boolean;
  words_per_minute?: number | null;
  filler_words_count?: number | null;
  filler_words_ratio?: number | null;
  centered_gaze_ratio?: number | null;
  head_stability_score?: number | null;
  hand_gestures_per_minute?: number | null;
  transcript_snippet?: string | null;
}

export interface SessionListResponse {
  total: number;
  limit: number;
  offset: number;
  sessions: SessionSummary[];
}

export interface SessionDetailResponse {
  session_id: string;
  title?: string | null;
  notes?: string | null;
  created_at: string;
  duration_seconds: number;
  language: string;
  has_audio: boolean;
  has_visual: boolean;
  transcript?: string | null;
  audio_metrics?: AudioMetrics | null;
  audio_segments: AudioSegment[];
  audio_words: WordTimestamp[];
  visual_metrics?: VisualMetrics | null;
  presentation?: PresentationAssessment | null;
  feature_vector?: SessionFeatureVector | null;
}

export interface SessionCreateRequest {
  session_id?: string;
  title?: string;
  notes?: string;
  language?: string;
  duration_seconds?: number;
  created_at?: string;
  transcript?: string;
  audio_metrics?: AudioMetrics;
  audio_segments?: AudioSegment[];
  audio_words?: WordTimestamp[];
  visual_metrics?: VisualMetrics;
  audio_analysis?: AudioAnalysisResponse;
  visual_analysis?: VisualAnalysisResponse;
}

export interface SessionDeleteResponse {
  session_id: string;
  deleted: boolean;
  message: string;
}

export interface HealthResponse {
  status: string;
  version: string;
  service: string;
  environment?: string;
  auth_required?: boolean;
  database_status?: string;
  database_backend?: string;
  whisper_model?: string;
  whisper_loaded?: boolean;
  transcription_mode?: string;
  low_memory_mode?: boolean;
  ai_credentials_configured?: boolean;
  demo_mode_enabled?: boolean;
}

export interface AccessStatusResponse {
  environment: string;
  auth_required: boolean;
  access_configured: boolean;
  multi_user_isolation: boolean;
  registration_enabled: boolean;
  invite_code_required: boolean;
  demo_mode_enabled: boolean;
  database_backend: string;
  transcription_mode: string;
  notice: string;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  user_id: string;
  email: string;
  role?: "candidate" | "admin";
  expires_in_seconds: number;
}

export interface AccessVerifyResponse {
  authenticated: boolean;
  owner_id: string;
  message: string;
}

export interface DemoOverviewResponse {
  is_demo: boolean;
  notice: string;
  sample_session: SessionDetailResponse;
  sample_coaching: CoachingEvaluationResponse;
  sample_analytics: AnalyticsDashboardResponse;
}

export interface DeliveryAlert {
  timestamp_seconds: number;
  alert_type: string;
  message: string;
  severity: "info" | "warning" | "caution";
}

export interface LiveMetricsUpdate {
  elapsed_seconds: number;
  current_wpm_estimate?: number | null;
  recent_filler_count: number;
  current_pause_seconds: number;
  centered_gaze_ratio?: number | null;
  head_stability_score?: number | null;
  face_detected: boolean;
}

export interface StreamFinalReport {
  session_id: string;
  total_duration_seconds: number;
  audio_metrics?: AudioMetrics | null;
  visual_metrics?: VisualMetrics | null;
  transcript?: string | null;
  alerts_triggered_count: number;
  saved_to_db: boolean;
}

export interface STARFrameworkAnalysis {
  situation_detected: boolean;
  situation_snippet?: string | null;
  task_detected: boolean;
  task_snippet?: string | null;
  action_detected: boolean;
  action_snippet?: string | null;
  result_detected: boolean;
  result_snippet?: string | null;
  overall_star_score: number;
  star_summary: string;
}

export interface ContentClarityScore {
  score: number;
  word_count: number;
  conciseness_rating: string;
  filler_density_percent: number;
  observations: string[];
}

export interface DeliveryCoachingAdvice {
  pacing_feedback: string;
  pause_feedback: string;
  filler_feedback: string;
  visual_feedback: string;
  overall_delivery_summary: string;
}

export interface CoachingEvaluationRequest {
  session_id?: string | null;
  question_prompt?: string | null;
  transcript?: string | null;
  audio_metrics?: AudioMetrics | null;
  visual_metrics?: VisualMetrics | null;
}

export interface CoachingEvaluationResponse {
  session_id?: string | null;
  question_prompt?: string | null;
  clarity: ContentClarityScore;
  star_analysis: STARFrameworkAnalysis;
  delivery_advice: DeliveryCoachingAdvice;
  top_strengths: string[];
  areas_for_improvement: string[];
  sample_polished_excerpt?: string | null;
  evaluation_mode?: string;
  ai_credentials_configured?: boolean;
  is_verified_scoring?: boolean;
  ethical_disclaimer: string;
}

export interface InterviewQuestion {
  id: string;
  category: string;
  category_label: string;
  title: string;
  context_hint: string;
  target_duration_seconds: number;
  difficulty: string;
}

export interface CategorySummary {
  category: string;
  label: string;
  count: number;
}

export interface QuestionListResponse {
  questions: InterviewQuestion[];
  total: number;
  categories: CategorySummary[];
}

export interface MockTrackDefinition {
  track_id: string;
  track_name: string;
  description: string;
  difficulty: string;
  estimated_duration_minutes: number;
  question_count: number;
  questions: InterviewQuestion[];
}

export interface MockTrackListResponse {
  tracks: MockTrackDefinition[];
  total: number;
}

export interface CustomTrackRequest {
  track_name?: string;
  question_ids: string[];
}

export interface MockQuestionResult {
  question: InterviewQuestion;
  session: SessionDetailResponse;
}

export interface MockInterviewCompletedReport {
  track: MockTrackDefinition;
  results: MockQuestionResult[];
  averageWpm: number;
  averageFillerRatio: number;
  averageGazeRatio: number;
  averageStability: number;
  totalDurationSeconds: number;
}



// ---------------------------------------------------------------------------
// v2 interviews (WP3): text-mode interview domain
// ---------------------------------------------------------------------------

export type InterviewStatus = "draft" | "active" | "completed" | "abandoned";
export type InterviewTurnStatus = "asked" | "answered" | "skipped";
export type InterviewTurnKind = "question" | "follow_up" | "clarification";
export type DecisionAction = "start" | "next_question" | "follow_up" | "clarify" | "end";
export type EvaluationStatus = "pending" | "running" | "completed" | "failed";
export type InterviewType = "behavioral" | "technical" | "system_design" | "leadership" | "mixed";
export type InterviewDifficulty = "junior" | "mid" | "senior" | "staff";

export interface CreateInterviewRequest {
  role_title?: string | null;
  job_context_id?: string | null;
  resume_id?: string | null;
  interview_type: InterviewType;
  difficulty?: InterviewDifficulty | null;
  question_count: number;
  question_ids?: string[] | null;
  mode?: "text";
  adaptive?: boolean;
  max_follow_ups_per_question?: number;
  /** Omit for a default from the plan; 0 = no limit. */
  time_budget_minutes?: number | null;
}

export interface InterviewClarification {
  request_text?: string | null;
  response_text: string;
  created_at: string;
}

export interface InterviewDecision {
  decision_id: string;
  sequence: number;
  actor: "orchestrator" | "candidate";
  action: DecisionAction;
  reason_code: string;
  reason: string;
  from_turn_id?: string | null;
  to_turn_id?: string | null;
  signals: Record<string, unknown>;
  created_at: string;
}

export interface InterviewCoverageItem {
  category: string;
  competencies: string[];
  planned: number;
  asked: number;
  answered: number;
  assessed: number;
  follow_ups: number;
  average_score?: number | null;
}

export interface InterviewOrchestration {
  adaptive: boolean;
  max_follow_ups_per_question: number;
  follow_ups_used: number;
  time_budget_seconds?: number | null;
  elapsed_seconds?: number | null;
  time_left_seconds?: number | null;
  target_difficulty?: string | null;
  difficulty_bounds?: string[] | null;
  plan_cursor: number;
}

export interface InterviewAnswer {
  answer_id: string;
  input_mode: string;
  answer_text: string;
  word_count: number;
  created_at: string;
  voice_session_id?: string | null;
  transcript_edited?: boolean;
  communication?: AudioMetrics | null;
  presentation?: PresentationAssessment | null;
}

/** A transcribed voice answer awaiting the candidate's confirmation (WP8). */
export interface VoiceTranscription {
  voice_session_id: string;
  transcript: string;
  language: string;
  duration_seconds: number;
  word_count: number;
  communication: AudioMetrics;
  presentation?: PresentationAssessment | null;
}

export interface RubricDimensionScore {
  dimension: string;
  label: string;
  weight: number;
  score: number | null;
  status: "assessed" | "not_assessed" | "capped_no_evidence" | "capped_incorrect_claim";
  rationale: string;
  evidence: string[];
}

export interface IncorrectClaim {
  quote: string;
  issue: string;
  severity: "major" | "minor";
}

export interface InterviewEvaluationResult {
  // WP6 rubric result (scoring_method "rubric_llm" or "rubric_guard")
  schema_version?: string;
  rubric_id?: string;
  rubric_title?: string;
  scoring_method?: string;
  assessable?: boolean;
  overall_score?: number | null;
  band?: "strong" | "solid" | "developing" | "weak" | null;
  max_dimension_score?: number;
  dimension_scores?: RubricDimensionScore[];
  strengths?: string[];
  weaknesses?: string[];
  concepts_covered?: string[];
  missing_concepts?: string[];
  incorrect_claims?: IncorrectClaim[];
  deduction_rationale?: string;
  improved_answer_example?: string | null;
  improved_answer_label?: string;
  confidence?: "low" | "medium" | "high";
  warnings?: string[];
  structure_hints?: {
    label: string;
    word_count: number;
    conciseness: string;
    observations: string[];
    star?: { situation: boolean; task: boolean; action: boolean; result: boolean };
  } | null;
  // Interim heuristic feedback (no LLM configured)
  top_strengths?: string[];
  areas_for_improvement?: string[];
  sample_polished_excerpt?: string | null;
  evaluation_mode?: string;
  is_verified_scoring?: boolean;
  notice?: string;
  star_analysis?: { overall_star_score?: number } | null;
  clarity?: { score?: number } | null;
}

export interface InterviewEvaluation {
  evaluation_id: string;
  answer_id: string;
  version: number;
  status: EvaluationStatus;
  evaluator?: string | null;
  rubric_version?: string | null;
  provider?: string | null;
  model?: string | null;
  result?: InterviewEvaluationResult | null;
  error_code?: string | null;
  created_at: string;
  updated_at: string;
}

export interface InterviewTurn {
  turn_id: string;
  turn_index: number;
  status: InterviewTurnStatus;
  turn_kind?: InterviewTurnKind;
  parent_turn_id?: string | null;
  plan_index?: number | null;
  clarifications?: InterviewClarification[];
  question_id?: string | null;
  question_text: string;
  question_category?: string | null;
  difficulty?: string | null;
  provenance: string;
  asked_at: string;
  answered_at?: string | null;
  answer?: InterviewAnswer | null;
  evaluation?: InterviewEvaluation | null;
}

export interface InterviewSummary {
  interview_id: string;
  status: InterviewStatus;
  mode: string;
  role_title: string;
  interview_type: string;
  difficulty?: string | null;
  planned_question_count: number;
  current_turn_index: number;
  version: number;
  job_context_id?: string | null;
  resume_id?: string | null;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  ended_at?: string | null;
}

export interface InterviewDetail extends InterviewSummary {
  turns: InterviewTurn[];
  current_turn?: InterviewTurn | null;
  answered_count: number;
  pending_evaluations: number;
  orchestration?: InterviewOrchestration | null;
  coverage?: InterviewCoverageItem[];
  last_decision?: InterviewDecision | null;
}

export interface InterviewListResponse {
  interviews: InterviewSummary[];
  total: number;
}

export interface SubmitAnswerResponse {
  replayed: boolean;
  interview_version: number;
  turn: InterviewTurn;
}

// ---------------------------------------------------------------------------
// WP4: job context, resume, profile
// ---------------------------------------------------------------------------

export type Seniority = "junior" | "mid" | "senior" | "staff";

export interface CompanyFact {
  text: string;
  source: "job_description" | "user_notes";
  verified: boolean;
}

export interface ParsedJobDescription {
  responsibilities: string[];
  requirements: string[];
  preferred: string[];
  required_skills: string[];
  preferred_skills: string[];
  mentioned_skills: string[];
  years_required?: number | null;
  seniority_hint?: Seniority | null;
  company_facts: CompanyFact[];
}

export interface JobContext {
  job_context_id: string;
  role_title: string;
  company_name?: string | null;
  seniority?: Seniority | null;
  effective_seniority?: Seniority | null;
  jd_text?: string | null;
  company_notes?: string | null;
  parsed: ParsedJobDescription;
  parse_method: string;
  created_at: string;
  updated_at: string;
}

export interface JobContextInput {
  role_title: string;
  company_name?: string | null;
  seniority?: Seniority | null;
  jd_text?: string | null;
  company_notes?: string | null;
}

export type ResumeSection =
  | "summary"
  | "skills"
  | "experience"
  | "education"
  | "projects"
  | "certifications";

export type FieldProvenance = "extracted" | "llm_extracted" | "user_entered" | "user_verified";

export interface ResumeField {
  section: ResumeSection;
  key: string;
  value: Record<string, unknown>;
  provenance: FieldProvenance;
  confidence?: number | null;
}

export interface ResumeSummary {
  resume_id: string;
  filename: string;
  file_type: string;
  size_bytes: number;
  page_count?: number | null;
  status: string;
  parse_method: string;
  created_at: string;
  updated_at: string;
}

export interface ResumeDetail extends ResumeSummary {
  text_chars: number;
  text_truncated: boolean;
  warnings: string[];
  sections: Record<ResumeSection, ResumeField[]>;
  skills: string[];
  years_experience?: number | null;
  removed_count: number;
  extracted_text?: string | null;
  reused: boolean;
  skipped_user_fields: number;
}

export interface FieldCorrection {
  section: ResumeSection;
  key?: string | null;
  action: "set" | "verify" | "remove";
  value?: Record<string, unknown> | null;
}

export interface SkillSource {
  name: string;
  declared: boolean;
  from_resume: boolean;
  resume_provenance?: FieldProvenance | null;
}

export interface CandidateProfile {
  display_name?: string | null;
  target_role?: string | null;
  years_experience?: number | null;
  skills: string[];
  default_resume_id?: string | null;
  default_job_context_id?: string | null;
  skill_sources: SkillSource[];
  created_at: string;
  updated_at: string;
}

export type ProfileUpdate = Partial<
  Pick<
    CandidateProfile,
    | "display_name"
    | "target_role"
    | "years_experience"
    | "skills"
    | "default_resume_id"
    | "default_job_context_id"
  >
>;

// ---------------------------------------------------------------------------
// WP5: question bank v2 and grounded generation
// ---------------------------------------------------------------------------

export type QuestionType = "behavioral" | "technical" | "system_design" | "leadership" | "hr";
export type QuestionLifecycle = "draft" | "approved" | "retired";
export type QuestionProvenance = "approved_bank" | "generated" | "user_entered";

export interface GroundingRef {
  source: string;
  kind: string;
  value: string;
}

export interface BankQuestion {
  question_id: string;
  text: string;
  question_type: QuestionType;
  category_label?: string | null;
  difficulty?: InterviewDifficulty | null;
  role_tags: string[];
  skills: string[];
  competencies: string[];
  expected_concepts: string[];
  grounding: GroundingRef[];
  rubric_ref?: string | null;
  context_hint: string;
  target_duration_seconds: number;
  provenance: QuestionProvenance;
  lifecycle: QuestionLifecycle;
  shared: boolean;
  source_job_context_id?: string | null;
  source_resume_id?: string | null;
  generation_model?: string | null;
  created_at: string;
}

export interface GenerateQuestionsRequest {
  job_context_id?: string | null;
  resume_id?: string | null;
  role_title?: string | null;
  interview_type: InterviewType;
  difficulty?: InterviewDifficulty | null;
  count: number;
}

export interface GenerateQuestionsResponse {
  method: "ai" | "fallback";
  questions: BankQuestion[];
  rejected: { text: string; reason: string }[];
  warnings: string[];
}

// ---------------------------------------------------------------- WP9 presentation

export const PRESENTATION_CATEGORY = "Professional Presentation & Non-verbal Communication";

export type PresentationContext = "practice" | "interview";

export type PresentationNotAssessedReason =
  | "camera_off"
  | "consent_missing"
  | "consent_withdrawn"
  | "insufficient_sample"
  | "face_not_visible"
  | "low_tracking_quality"
  | "pose_not_tracked";

/** Browser-side observations over one short window; no landmarks, no video, no gaze. */
export interface PresentationWindow {
  t_start: number;
  t_end: number;
  frames: number;
  face_frames: number;
  pose_frames: number;
  yaw_deg: number | null;
  pitch_deg: number | null;
  roll_deg: number | null;
  face_cx: number | null;
  face_cy: number | null;
  face_height: number | null;
  head_motion: number | null;
  hands_visible_frames: number;
  wrist_speed: number | null;
}

export interface PresentationAnalyzerInfo {
  engine: string;
  version?: string | null;
  models: string[];
  sample_fps?: number | null;
}

export interface PresentationSubmission {
  consent_id: string;
  windows: PresentationWindow[];
  analyzer?: PresentationAnalyzerInfo;
}

export interface PresentationDimension {
  key: "framing" | "head_orientation" | "stability" | "hands";
  label: string;
  state: "assessed" | "not_assessed";
  reason?: PresentationNotAssessedReason | null;
  value?: number | null;
  level?: string | null;
  observation: string;
  uncertainty?: "low" | "medium" | "high" | null;
}

export interface PresentationAssessment {
  category: string;
  state: "assessed" | "not_assessed";
  reason?: PresentationNotAssessedReason | null;
  message?: string | null;
  consent_id?: string | null;
  policy_version?: string | null;
  observed_seconds: number;
  windows: number;
  tracking_quality?: number | null;
  dimensions: PresentationDimension[];
  observations: string[];
  analyzer?: PresentationAnalyzerInfo | null;
  affects_semantic_scores: false;
  disclaimer: string;
}

export interface PresentationPolicy {
  policy_version: string;
  category: string;
  title: string;
  summary: string[];
  retention: string;
  analyzer: string;
}

export interface PresentationConsent {
  consent_id: string;
  context: PresentationContext;
  interview_id?: string | null;
  policy_version: string;
  granted_at: string;
  withdrawn_at?: string | null;
  active: boolean;
}
