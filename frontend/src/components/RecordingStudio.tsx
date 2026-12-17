import React, { useState, useRef, useEffect, useCallback } from "react";
import {
  Video,
  VideoOff,
  Mic,
  MicOff,
  Square,
  Upload,
  Sparkles,
  HelpCircle,
  AlertCircle,
  Loader2,
  FileAudio,
  Radio,
  Bell,
  Clock,
  Target,
  Lightbulb,
  RefreshCw,
} from "lucide-react";
import { api } from "../services/api";
import { AudioMeter } from "./AudioMeter";
import { requestPracticeMediaStream } from "../utils/media";
import {
  CategorySummary,
  DeliveryAlert,
  InterviewQuestion,
  SessionDetailResponse,
} from "../types";

const PRESET_QUESTIONS = [
  "Tell me about yourself and your professional background.",
  "Describe a challenging technical project you led and how you overcame obstacles.",
  "Why are you interested in joining our team and this specific role?",
  "How do you handle disagreement or pushback from stakeholders or colleagues?",
  "Explain a complex technical concept as if you were explaining it to a non-technical manager.",
  "What is your approach to prioritizing multiple urgent tasks under tight deadlines?",
];

interface RecordingStudioProps {
  onSessionCreated: (session: SessionDetailResponse) => void;
}

export const RecordingStudio: React.FC<RecordingStudioProps> = ({ onSessionCreated }) => {
  const [selectedQuestion, setSelectedQuestion] = useState(PRESET_QUESTIONS[0]);
  const [customQuestion, setCustomQuestion] = useState("");
  const [sessionNotes, setSessionNotes] = useState("");
  const [activeMode, setActiveMode] = useState<"live" | "upload">("live");
  const [useRealtimeWs, setUseRealtimeWs] = useState(true);

  // Question bank integration
  const [bankQuestions, setBankQuestions] = useState<InterviewQuestion[]>([]);
  const [categories, setCategories] = useState<CategorySummary[]>([]);
  const [selectedCategory, setSelectedCategory] = useState<string>("all");
  const [selectedQuestionObj, setSelectedQuestionObj] = useState<InterviewQuestion | null>(null);

  useEffect(() => {
    let isMounted = true;
    api.listQuestions().then((res) => {
      if (isMounted && res.questions.length > 0) {
        setBankQuestions(res.questions);
        setCategories(res.categories);
        setSelectedQuestionObj(res.questions[0]);
        setSelectedQuestion(res.questions[0].title);
      }
    }).catch(() => {
      // Fallback to presets
    });
    return () => {
      isMounted = false;
    };
  }, []);

  const filteredQuestions =
    selectedCategory === "all"
      ? bankQuestions.length > 0
        ? bankQuestions
        : PRESET_QUESTIONS.map((title, i) => ({
            id: `preset-${i}`,
            category: "general",
            category_label: "General",
            title,
            context_hint:
              "Structure your answer using STAR: Situation, Task, Action, and Result.",
            target_duration_seconds: 120,
            difficulty: "mid",
          }))
      : bankQuestions.filter((q) => q.category === selectedCategory);

  const handleSelectQuestion = (title: string) => {
    setSelectedQuestion(title);
    const found = bankQuestions.find((q) => q.title === title) || null;
    setSelectedQuestionObj(found);
  };

  const handleSelectCategory = (categoryKey: string) => {
    setSelectedCategory(categoryKey);
    const sub =
      categoryKey === "all"
        ? bankQuestions
        : bankQuestions.filter((q) => q.category === categoryKey);
    if (sub.length > 0) {
      setSelectedQuestion(sub[0].title);
      setSelectedQuestionObj(sub[0]);
    }
  };

  // Media states
  const [mediaStream, setMediaStream] = useState<MediaStream | null>(null);
  const [isInitializingMedia, setIsInitializingMedia] = useState(false);
  const [hasCamera, setHasCamera] = useState(true);
  const [hasMic, setHasMic] = useState(true);
  const [isRecording, setIsRecording] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);

  // Live real-time feedback alerts
  const [liveAlerts, setLiveAlerts] = useState<DeliveryAlert[]>([]);

  // Upload state
  const [uploadedFile, setUploadedFile] = useState<File | null>(null);

  // Processing state
  const [isProcessing, setIsProcessing] = useState(false);
  const [processingStatus, setProcessingStatus] = useState("");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const pendingChunkEncodesRef = useRef<Promise<void>[]>([]);
  const timerIntervalRef = useRef<number | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const wsFailedRef = useRef<boolean>(false);
  const wsTimeoutRef = useRef<number | null>(null);

  // Stop camera & mic on unmount or mode switch
  const cleanupMedia = useCallback(() => {
    if (mediaStream) {
      mediaStream.getTracks().forEach((track) => track.stop());
      setMediaStream(null);
    }
    if (timerIntervalRef.current) {
      clearInterval(timerIntervalRef.current);
      timerIntervalRef.current = null;
    }
    if (wsTimeoutRef.current) {
      clearTimeout(wsTimeoutRef.current);
      wsTimeoutRef.current = null;
    }
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
  }, [mediaStream]);

  useEffect(() => {
    return () => {
      cleanupMedia();
    };
  }, [cleanupMedia]);

  // Request user camera and microphone with HTTPS / secure-context guard
  const initializeMedia = async () => {
    setIsInitializingMedia(true);
    setErrorMessage(null);
    const result = await requestPracticeMediaStream();
    setMediaStream(result.stream);
    setHasCamera(result.hasCamera);
    setHasMic(result.hasMic);
    if (result.error) {
      setErrorMessage(result.error);
    }
    if (videoRef.current && result.stream && result.hasCamera) {
      videoRef.current.srcObject = result.stream;
    }
    setIsInitializingMedia(false);
  };

  useEffect(() => {
    if (activeMode === "live" && !mediaStream) {
      initializeMedia();
    } else if (activeMode === "upload") {
      cleanupMedia();
    }
  }, [activeMode]);

  // Update video element when mediaStream changes
  useEffect(() => {
    if (videoRef.current && mediaStream && hasCamera) {
      videoRef.current.srcObject = mediaStream;
    }
  }, [mediaStream, hasCamera]);

  // Helper to push a temporary live alert
  const addLiveAlert = (alert: DeliveryAlert) => {
    setLiveAlerts((prev) => [...prev.slice(-2), alert]);
    setTimeout(() => {
      setLiveAlerts((prev) => prev.filter((a) => a.timestamp_seconds !== alert.timestamp_seconds));
    }, 4500);
  };

  // Convert blob to base64
  const blobToBase64 = (blob: Blob): Promise<string> => {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => {
        const base64data = (reader.result as string).split(",")[1];
        resolve(base64data);
      };
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  };

  // Start recording
  const handleStartRecording = async () => {
    if (!mediaStream) return;
    setErrorMessage(null);
    setLiveAlerts([]);
    audioChunksRef.current = [];
    pendingChunkEncodesRef.current = [];
    wsFailedRef.current = false;
    if (wsTimeoutRef.current) {
      clearTimeout(wsTimeoutRef.current);
      wsTimeoutRef.current = null;
    }

    const questionTitle = customQuestion.trim() || selectedQuestion;

    try {
      const audioTracks = mediaStream.getAudioTracks();
      if (audioTracks.length === 0) {
        setErrorMessage("No audio track detected in media stream.");
        return;
      }
      const audioStream = new MediaStream(audioTracks);

      const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "audio/ogg";

      const recorder = new MediaRecorder(audioStream, { mimeType });
      mediaRecorderRef.current = recorder;

      let elapsedSec = 0;

      // Connect WebSocket and wait briefly for handshake before starting MediaRecorder
      // so chunk 0 (containing container header) is never lost.
      if (useRealtimeWs) {
        await new Promise<void>((resolve) => {
          let settled = false;
          const finishInit = () => {
            if (!settled) {
              settled = true;
              resolve();
            }
          };
          const connectTimer = window.setTimeout(() => {
            wsFailedRef.current = true;
            finishInit();
          }, 3000);

          try {
            const wsUrl = api.getWebSocketUrl();
            const ws = new WebSocket(wsUrl);
            wsRef.current = ws;

            ws.onopen = () => {
              const authMessage = api.getWebSocketAuthMessage();
              if (authMessage) {
                ws.send(authMessage);
              }
              ws.send(
                JSON.stringify({
                  type: "stream_start",
                  config: {
                    title: questionTitle,
                    notes: sessionNotes.trim() || undefined,
                    language: "en",
                    save_to_database: true,
                  },
                })
              );
            };

            ws.onmessage = async (event) => {
              try {
                const msg = JSON.parse(event.data);
                if (msg.type === "stream_ready") {
                  clearTimeout(connectTimer);
                  finishInit();
                } else if (msg.type === "alert" && msg.alert) {
                  addLiveAlert(msg.alert);
                } else if (msg.type === "error" && msg.message) {
                  console.warn("WebSocket server notice:", msg.message);
                } else if (msg.type === "final_report" && msg.report) {
                  if (wsTimeoutRef.current) {
                    clearTimeout(wsTimeoutRef.current);
                    wsTimeoutRef.current = null;
                  }
                  if (wsFailedRef.current) {
                    return;
                  }
                  if (wsRef.current) {
                    wsRef.current.close();
                    wsRef.current = null;
                  }
                  if (msg.report.saved_to_db && msg.report.session_id && msg.report.audio_metrics) {
                    try {
                      const saved = await api.getSession(msg.report.session_id);
                      setIsProcessing(false);
                      setProcessingStatus("");
                      onSessionCreated(saved);
                      return;
                    } catch (e) {
                      console.warn("Could not retrieve session from WS report:", e);
                    }
                  }
                  const audioBlob = new Blob(audioChunksRef.current, { type: mimeType });
                  await processAndSaveSession(audioBlob, "practice_recording.webm", elapsedSec);
                }
              } catch {
                // Non-JSON WS frame
              }
            };

            ws.onerror = () => {
              wsFailedRef.current = true;
              clearTimeout(connectTimer);
              finishInit();
            };

            ws.onclose = () => {
              clearTimeout(connectTimer);
              finishInit();
            };
          } catch {
            wsFailedRef.current = true;
            clearTimeout(connectTimer);
            finishInit();
          }
        });
      }

      recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
          audioChunksRef.current.push(event.data);

          if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN && !wsFailedRef.current) {
            const encodePromise = blobToBase64(event.data)
              .then((b64) => {
                if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
                  wsRef.current.send(
                    JSON.stringify({
                      type: "audio_chunk",
                      data: b64,
                      elapsed_seconds: elapsedSec,
                    })
                  );
                }
              })
              .catch(() => {
                // Ignore chunk streaming error
              });
            pendingChunkEncodesRef.current.push(encodePromise);
          }
        }
      };

      recorder.onstop = async () => {
        await Promise.allSettled(pendingChunkEncodesRef.current);
        const audioBlob = new Blob(audioChunksRef.current, { type: mimeType });

        if (audioBlob.size < 500) {
          setIsProcessing(false);
          setIsRecording(false);
          setErrorMessage(
            "Recording was too short or no audio was detected. Please record for at least a few seconds."
          );
          if (wsRef.current) {
            wsRef.current.close();
            wsRef.current = null;
          }
          return;
        }

        if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN && !wsFailedRef.current) {
          setIsProcessing(true);
          setProcessingStatus("Consolidating live stream metrics...");
          wsRef.current.send(JSON.stringify({ type: "stream_stop" }));

          // Safety timeout for cold transcription
          wsTimeoutRef.current = window.setTimeout(async () => {
            console.warn("WebSocket final_report timeout, falling back to batch upload");
            wsFailedRef.current = true;
            if (wsRef.current) {
              wsRef.current.close();
              wsRef.current = null;
            }
            await processAndSaveSession(audioBlob, "practice_recording.webm", elapsedSec);
          }, 30000);
        } else {
          await processAndSaveSession(
            audioBlob,
            "practice_recording.webm",
            elapsedSec || recordingSeconds
          );
        }
      };

      recorder.start(800); // 800ms chunks
      setIsRecording(true);
      setRecordingSeconds(0);

      timerIntervalRef.current = window.setInterval(() => {
        elapsedSec += 1;
        setRecordingSeconds((prev) => prev + 1);
      }, 1000);
    } catch (err: unknown) {
      setErrorMessage(`Failed to start recording: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  // Stop recording
  const handleStopRecording = () => {
    if (timerIntervalRef.current) {
      clearInterval(timerIntervalRef.current);
      timerIntervalRef.current = null;
    }
    if (mediaRecorderRef.current && isRecording) {
      mediaRecorderRef.current.stop();
      setIsRecording(false);
    }
  };

  // Toggle Camera
  const toggleCamera = () => {
    if (!mediaStream) return;
    const videoTracks = mediaStream.getVideoTracks();
    if (videoTracks.length > 0) {
      const enabled = !videoTracks[0].enabled;
      videoTracks[0].enabled = enabled;
      setHasCamera(enabled);
    }
  };

  // Toggle Mic
  const toggleMic = () => {
    if (!mediaStream) return;
    const audioTracks = mediaStream.getAudioTracks();
    if (audioTracks.length > 0) {
      const enabled = !audioTracks[0].enabled;
      audioTracks[0].enabled = enabled;
      setHasMic(enabled);
    }
  };

  // Process and save session to backend (batch path — no synthetic visual metrics)
  const processAndSaveSession = async (
    audioData: Blob | File,
    filename: string,
    durationSeconds: number
  ) => {
    setIsProcessing(true);
    setErrorMessage(null);

    const questionTitle = customQuestion.trim() || selectedQuestion;

    try {
      setProcessingStatus("Transcribing speech with faster-whisper and computing delivery metrics...");
      const audioAnalysis = await api.analyzeAudio(audioData, filename, 0.5, "en");
      const duration = audioAnalysis.metrics.total_duration_seconds || durationSeconds || 0;

      setProcessingStatus("Persisting session metrics and feature vectors to database...");
      const savedSession = await api.createSession({
        title: questionTitle,
        notes: sessionNotes.trim() || undefined,
        language: audioAnalysis.language || "en",
        duration_seconds: duration,
        transcript: audioAnalysis.transcript,
        audio_metrics: audioAnalysis.metrics,
        audio_segments: audioAnalysis.segments,
        audio_words: audioAnalysis.words,
      });

      onSessionCreated(savedSession);
    } catch (err: unknown) {
      setErrorMessage(
        `Analysis failed: ${err instanceof Error ? err.message : String(err)}`
      );
    } finally {
      setIsProcessing(false);
      setProcessingStatus("");
    }
  };

  const handleUploadSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!uploadedFile) return;
    await processAndSaveSession(uploadedFile, uploadedFile.name, 0);
  };

  const formatTime = (secs: number) => {
    const m = Math.floor(secs / 60);
    const s = secs % 60;
    return `${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
  };

  return (
    <div className="studio-container">
      {/* Question Selector Card */}
      <div className="card question-card">
        <div className="card-header">
          <div className="card-title-row">
            <Sparkles className="icon-primary" size={20} />
            <h2 className="card-title">Interview Prompt & Setup</h2>
          </div>
          <div className="flex-row items-center gap-10">
            <label className="toggle-label" title="Stream live audio and landmark frames over WebSocket for instant pacing alerts">
              <input
                type="checkbox"
                checked={useRealtimeWs}
                onChange={(e) => setUseRealtimeWs(e.target.checked)}
                disabled={isRecording || isProcessing}
              />
              <Radio size={14} className="icon-primary" />
              <span>Real-Time Live Feedback (WebSocket)</span>
            </label>
            <span className="badge-subtle">Step 1 of 2</span>
          </div>
        </div>

        {categories.length > 0 && (
          <div className="form-group">
            <label className="form-label">Filter Question Topic:</label>
            <div className="category-pills">
              <button
                type="button"
                className={`category-pill ${selectedCategory === "all" ? "active" : ""}`}
                onClick={() => handleSelectCategory("all")}
                disabled={isRecording || isProcessing}
              >
                All Topics ({bankQuestions.length})
              </button>
              {categories.map((c) => (
                <button
                  key={c.category}
                  type="button"
                  className={`category-pill ${selectedCategory === c.category ? "active" : ""}`}
                  onClick={() => handleSelectCategory(c.category)}
                  disabled={isRecording || isProcessing}
                >
                  {c.label} ({c.count})
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor="prompt-select">
            Select Practice Question:
          </label>
          <select
            id="prompt-select"
            className="form-select"
            value={selectedQuestion}
            onChange={(e) => handleSelectQuestion(e.target.value)}
            disabled={isRecording || isProcessing}
          >
            {filteredQuestions.map((q) => (
              <option key={q.id} value={q.title}>
                {q.title}
              </option>
            ))}
          </select>
        </div>

        {selectedQuestionObj && !customQuestion.trim() && (
          <div className="question-hint-box">
            <div className="question-hint-meta">
              <span className="badge-primary">{selectedQuestionObj.category_label}</span>
              <span className="badge-subtle">
                <Target size={12} style={{ display: "inline", marginRight: "3px" }} />
                Level: {selectedQuestionObj.difficulty.toUpperCase()}
              </span>
              <span className="badge-subtle">
                <Clock size={12} style={{ display: "inline", marginRight: "3px" }} />
                Target: {Math.floor(selectedQuestionObj.target_duration_seconds / 60)}m{" "}
                {selectedQuestionObj.target_duration_seconds % 60
                  ? `${selectedQuestionObj.target_duration_seconds % 60}s`
                  : ""}
              </span>
            </div>
            <div className="question-hint-text">
              <Lightbulb
                size={16}
                className="text-amber-500"
                style={{ flexShrink: 0, marginTop: "2px" }}
              />
              <span>{selectedQuestionObj.context_hint}</span>
            </div>
          </div>
        )}

        <div className="form-group">
          <label className="form-label" htmlFor="custom-prompt">
            Or Enter Custom Question / Scenario:
          </label>
          <input
            id="custom-prompt"
            type="text"
            className="form-input"
            placeholder="e.g. How would you design a scalable notification service?"
            value={customQuestion}
            onChange={(e) => setCustomQuestion(e.target.value)}
            disabled={isRecording || isProcessing}
          />
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor="session-notes">
            Practice Notes / Reflections (Optional):
          </label>
          <textarea
            id="session-notes"
            className="form-textarea"
            rows={2}
            placeholder="Add reflections, key points you wanted to cover, or target competencies..."
            value={sessionNotes}
            onChange={(e) => setSessionNotes(e.target.value)}
            disabled={isRecording || isProcessing}
          />
        </div>
      </div>

      {/* Mode Selector Tabs */}
      <div className="mode-toggle">
        <button
          type="button"
          className={`mode-btn ${activeMode === "live" ? "active" : ""}`}
          onClick={() => setActiveMode("live")}
          disabled={isRecording || isProcessing}
        >
          <Mic size={18} />
          <span>Live Camera & Mic Recording</span>
        </button>
        <button
          type="button"
          className={`mode-btn ${activeMode === "upload" ? "active" : ""}`}
          onClick={() => setActiveMode("upload")}
          disabled={isRecording || isProcessing}
        >
          <Upload size={18} />
          <span>Upload Audio File</span>
        </button>
      </div>

      {errorMessage && (
        <div className="alert-error">
          <AlertCircle size={20} />
          <div>{errorMessage}</div>
        </div>
      )}

      {/* Live Recording Studio */}
      {activeMode === "live" && (
        <div className="card recording-card">
          <div className="video-viewport">
            {hasCamera ? (
              <video
                ref={videoRef}
                autoPlay
                muted
                playsInline
                className="video-element"
              />
            ) : (
              <div className="video-fallback">
                <VideoOff size={48} className="text-muted" />
                <p>Camera is disabled or unavailable. Audio recording remains active.</p>
              </div>
            )}

            {/* Geometric Framing Guide Overlay */}
            {hasCamera && (
              <div className="framing-overlay">
                <div className="framing-guide" title="Center face within guide for optimal delivery framing" />
                <div className="framing-hint">Framing Guide: Center eyes within oval</div>
              </div>
            )}

            {/* Live Floating Alerts */}
            {liveAlerts.length > 0 && (
              <div className="live-alerts-overlay">
                {liveAlerts.map((alert, idx) => (
                  <div key={idx} className={`live-alert-toast severity-${alert.severity}`}>
                    <Bell size={16} />
                    <span>{alert.message}</span>
                  </div>
                ))}
              </div>
            )}

            {/* Recording Timer Badge */}
            {isRecording && (
              <div className="recording-indicator">
                <span className="rec-dot" />
                <span className="rec-timer">{formatTime(recordingSeconds)}</span>
                {useRealtimeWs && <span className="rec-ws-badge">LIVE WS</span>}
              </div>
            )}
          </div>

          {/* Audio Level Meter */}
          <AudioMeter stream={mediaStream} isRecording={isRecording} />

          {/* Controls Bar */}
          <div className="recording-controls">
            <button
              type="button"
              className="btn-icon"
              onClick={toggleCamera}
              title={hasCamera ? "Turn off camera" : "Turn on camera"}
              disabled={isRecording || isProcessing}
            >
              {hasCamera ? <Video size={20} /> : <VideoOff size={20} />}
            </button>

            <button
              type="button"
              className="btn-icon"
              onClick={toggleMic}
              title={hasMic ? "Mute microphone" : "Unmute microphone"}
              disabled={isRecording || isProcessing}
            >
              {hasMic ? <Mic size={20} /> : <MicOff size={20} />}
            </button>

            {!isRecording ? (
              <button
                type="button"
                className="btn-primary btn-record"
                onClick={handleStartRecording}
                disabled={isProcessing || isInitializingMedia || !mediaStream}
              >
                {isInitializingMedia ? (
                  <Loader2 size={20} className="spinner" />
                ) : (
                  <Mic size={20} />
                )}
                <span>
                  {isInitializingMedia ? "Initializing Devices..." : "Start Practice Answer"}
                </span>
              </button>
            ) : (
              <button
                type="button"
                className="btn-danger btn-stop"
                onClick={handleStopRecording}
                disabled={isProcessing}
              >
                <Square size={20} />
                <span>Finish & Analyze ({formatTime(recordingSeconds)})</span>
              </button>
            )}

            {!mediaStream && !isInitializingMedia && (
              <button
                type="button"
                className="btn-secondary"
                onClick={initializeMedia}
                disabled={isRecording || isProcessing}
              >
                <RefreshCw size={16} />
                <span>Retry Camera &amp; Mic</span>
              </button>
            )}
          </div>

          <div className="privacy-callout">
            <HelpCircle size={16} />
            <span>
              <strong>Beta Privacy &amp; Visual Tracking Notice:</strong> Raw video is never uploaded or
              stored. Automated client-side landmark extraction is disabled in this beta build; the
              camera preview acts as a live framing guide while spoken audio is transcribed and
              analyzed.
            </span>
          </div>
        </div>
      )}

      {/* File Upload Alternative */}
      {activeMode === "upload" && (
        <div className="card upload-card">
          <form onSubmit={handleUploadSubmit} className="upload-form">
            <div className="dropzone">
              <FileAudio size={48} className="icon-primary dropzone-icon" />
              <h3>Upload Audio Recording</h3>
              <p className="dropzone-text">
                Supports .wav, .mp3, .m4a, .webm, .ogg, or .flac files (up to 50MB)
              </p>

              <input
                type="file"
                id="audio-upload-input"
                className="file-input"
                accept=".wav,.mp3,.m4a,.webm,.ogg,.flac,audio/*"
                onChange={(e) => {
                  if (e.target.files && e.target.files[0]) {
                    setUploadedFile(e.target.files[0]);
                  }
                }}
                disabled={isProcessing}
              />
              <label htmlFor="audio-upload-input" className="btn-secondary">
                Select Audio File
              </label>

              {uploadedFile && (
                <div className="file-info-chip">
                  <FileAudio size={16} />
                  <span>
                    {uploadedFile.name} ({(uploadedFile.size / 1024 / 1024).toFixed(2)} MB)
                  </span>
                </div>
              )}
            </div>

            <button
              type="submit"
              className="btn-primary btn-full"
              disabled={!uploadedFile || isProcessing}
            >
              <Sparkles size={18} />
              <span>Transcribe & Analyze Delivery Mechanics</span>
            </button>
          </form>
        </div>
      )}

      {/* Processing Modal Overlay */}
      {isProcessing && (
        <div className="modal-overlay">
          <div className="modal-content text-center">
            <Loader2 size={44} className="spinner icon-primary" />
            <h3 className="modal-title">Analyzing Practice Session</h3>
            <p className="modal-status">{processingStatus}</p>
            <div className="progress-bar-indeterminate" />
          </div>
        </div>
      )}
    </div>
  );
};
