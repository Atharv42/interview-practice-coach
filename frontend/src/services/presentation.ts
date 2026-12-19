/**
 * In-browser presentation analyser (WP9).
 *
 * MediaPipe Tasks Vision is loaded only when the candidate switches the feature on (dynamic
 * import, so it is not part of the main bundle). The face landmarker gives head orientation,
 * face position and size; the pose landmarker (lite) gives wrist visibility and movement.
 * Every ~2 s the frames are reduced to one numeric window; landmarks and video never leave
 * this module. Eye gaze is deliberately not computed.
 */
import type {
  PresentationAnalyzerInfo,
  PresentationSubmission,
  PresentationWindow,
} from "../types";

type Vision = typeof import("@mediapipe/tasks-vision");
type FaceLandmarker = import("@mediapipe/tasks-vision").FaceLandmarker;
type PoseLandmarker = import("@mediapipe/tasks-vision").PoseLandmarker;

const ASSET_BASE = (
  (import.meta.env.VITE_MEDIAPIPE_BASE_URL as string | undefined) || "/mediapipe"
).replace(/\/+$/, "");
export const ANALYZER_VERSION = "1.5.0";
const SAMPLE_MS = 200; // 5 fps for the face; pose runs on every other sample
const WINDOW_SECONDS = 2;
const MAX_WINDOWS = 1800;
const WRIST_VISIBLE = 0.5;

export class PresentationUnavailableError extends Error {}

interface FrameSample {
  t: number;
  face: boolean;
  yaw?: number;
  pitch?: number;
  roll?: number;
  cx?: number;
  cy?: number;
  height?: number;
  pose: boolean;
  handsVisible?: boolean;
  wristSpeed?: number;
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
const round = (v: number | null, digits = 4) =>
  v === null || !Number.isFinite(v) ? null : Number(v.toFixed(digits));

/** Head yaw/pitch/roll in degrees from the face mesh's 4x4 column-major transform. */
export function headAngles(m: number[]): { yaw: number; pitch: number; roll: number } {
  const r20 = m[2];
  const r21 = m[6];
  const r22 = m[10];
  const r10 = m[1];
  const r00 = m[0];
  const deg = 180 / Math.PI;
  let pitch = Math.atan2(r21, r22) * deg;
  if (pitch > 90) pitch -= 180;
  if (pitch < -90) pitch += 180;
  const yaw = Math.asin(clamp(-r20, -1, 1)) * deg;
  const roll = Math.atan2(r10, r00) * deg;
  return { yaw: clamp(yaw, -90, 90), pitch: clamp(pitch, -90, 90), roll: clamp(roll, -90, 90) };
}

/** Reduce the frames of one window to the numeric summary the server accepts. */
export function summarizeWindow(
  frames: FrameSample[],
  tStart: number,
  tEnd: number
): PresentationWindow {
  const face = frames.filter((f) => f.face);
  const pose = frames.filter((f) => f.pose);
  const cxs = face.map((f) => f.cx as number);
  const cys = face.map((f) => f.cy as number);
  const hs = face.map((f) => f.height as number);
  const meanH = mean(hs);
  let motion: number | null = null;
  if (face.length >= 2 && meanH) {
    const mx = mean(cxs) as number;
    const my = mean(cys) as number;
    const variance =
      face.reduce((acc, f) => acc + ((f.cx as number) - mx) ** 2 + ((f.cy as number) - my) ** 2, 0) /
      face.length;
    motion = clamp(Math.sqrt(variance) / meanH, 0, 10);
  }
  const speeds = pose.map((f) => f.wristSpeed).filter((v): v is number => v !== undefined);
  const angle = (key: "yaw" | "pitch" | "roll") => {
    const v = mean(face.map((f) => f[key] as number));
    return v === null ? null : round(clamp(v, -90, 90), 2);
  };
  return {
    t_start: round(tStart, 2) as number,
    t_end: round(Math.max(tEnd, tStart + 0.05), 2) as number,
    frames: Math.min(frames.length, 600),
    face_frames: Math.min(face.length, 600),
    pose_frames: Math.min(pose.length, 600),
    yaw_deg: angle("yaw"),
    pitch_deg: angle("pitch"),
    roll_deg: angle("roll"),
    face_cx: face.length ? round(clamp(mean(cxs) as number, 0, 1)) : null,
    face_cy: face.length ? round(clamp(mean(cys) as number, 0, 1)) : null,
    face_height: face.length ? round(clamp(meanH as number, 0, 1)) : null,
    head_motion: round(motion),
    hands_visible_frames: Math.min(pose.filter((f) => f.handsVisible).length, 600),
    wrist_speed: speeds.length ? round(clamp(mean(speeds) as number, 0, 50)) : null,
  };
}

let visionPromise: Promise<Vision> | null = null;

export class PresentationAnalyzer {
  private timer: number | null = null;
  private video: HTMLVideoElement | null = null;
  private startedAt = 0;
  private windowStart = 0;
  private frames: FrameSample[] = [];
  private windows: PresentationWindow[] = [];
  private tick = 0;
  private lastWrists: { t: number; pts: Array<{ x: number; y: number } | null> } | null = null;
  private lastFaceTs = 0;
  private lastPoseTs = 0;
  faceVisible = false;

  private constructor(
    private face: FaceLandmarker,
    private pose: PoseLandmarker | null
  ) {}

  /** Load the runtime and models (lazy). Throws PresentationUnavailableError when it cannot. */
  static async create(): Promise<PresentationAnalyzer> {
    try {
      visionPromise ??= import("@mediapipe/tasks-vision");
      const vision = await visionPromise;
      const fileset = await vision.FilesetResolver.forVisionTasks(`${ASSET_BASE}/wasm`);
      const make = async <T>(fn: (delegate: "GPU" | "CPU") => Promise<T>): Promise<T> => {
        try {
          return await fn("GPU");
        } catch {
          return fn("CPU");
        }
      };
      const face = await make((delegate) =>
        vision.FaceLandmarker.createFromOptions(fileset, {
          baseOptions: { modelAssetPath: `${ASSET_BASE}/models/face_landmarker.task`, delegate },
          runningMode: "VIDEO",
          numFaces: 1,
          outputFacialTransformationMatrixes: true,
          outputFaceBlendshapes: false,
        })
      );
      let pose: PoseLandmarker | null = null;
      try {
        pose = await make((delegate) =>
          vision.PoseLandmarker.createFromOptions(fileset, {
            baseOptions: {
              modelAssetPath: `${ASSET_BASE}/models/pose_landmarker_lite.task`,
              delegate,
            },
            runningMode: "VIDEO",
            numPoses: 1,
          })
        );
      } catch {
        pose = null; // hands are then reported as not assessed
      }
      return new PresentationAnalyzer(face, pose);
    } catch (err) {
      throw new PresentationUnavailableError(
        `Presentation analysis could not start in this browser (${
          err instanceof Error ? err.message : String(err)
        }).`
      );
    }
  }

  info(): PresentationAnalyzerInfo {
    return {
      engine: "mediapipe-tasks-vision",
      version: ANALYZER_VERSION,
      models: this.pose
        ? ["face_landmarker", "pose_landmarker_lite"]
        : ["face_landmarker"],
      sample_fps: 1000 / SAMPLE_MS,
    };
  }

  start(video: HTMLVideoElement): void {
    this.stopTimer();
    this.video = video;
    this.frames = [];
    this.windows = [];
    this.tick = 0;
    this.lastWrists = null;
    this.startedAt = performance.now();
    this.windowStart = 0;
    this.timer = window.setInterval(() => this.sample(), SAMPLE_MS);
  }

  /** Stop sampling and return the windows (flushing the partial last one). */
  stop(): PresentationWindow[] {
    this.stopTimer();
    this.flush(true);
    const out = this.windows;
    this.windows = [];
    return out;
  }

  submission(consentId: string, windows: PresentationWindow[]): PresentationSubmission {
    return { consent_id: consentId, windows, analyzer: this.info() };
  }

  close(): void {
    this.stopTimer();
    this.face.close();
    this.pose?.close();
  }

  private stopTimer() {
    if (this.timer !== null) {
      window.clearInterval(this.timer);
      this.timer = null;
    }
  }

  private elapsed(): number {
    return (performance.now() - this.startedAt) / 1000;
  }

  private flush(final = false) {
    const t = this.elapsed();
    if (!final && t - this.windowStart < WINDOW_SECONDS) return;
    if (this.frames.length && t > this.windowStart && this.windows.length < MAX_WINDOWS) {
      this.windows.push(summarizeWindow(this.frames, this.windowStart, Math.min(t, this.windowStart + 10)));
    }
    this.frames = [];
    this.windowStart = t;
  }

  private sample() {
    const video = this.video;
    if (!video || video.readyState < 2 || video.videoWidth === 0) return;
    const now = performance.now();
    const t = this.elapsed();
    const frame: FrameSample = { t, face: false, pose: false };
    try {
      const faceTs = Math.max(now, this.lastFaceTs + 1);
      this.lastFaceTs = faceTs;
      const res = this.face.detectForVideo(video, faceTs);
      const lm = res.faceLandmarks?.[0];
      if (lm && lm.length) {
        let minX = 1, maxX = 0, minY = 1, maxY = 0;
        for (const p of lm) {
          minX = Math.min(minX, p.x);
          maxX = Math.max(maxX, p.x);
          minY = Math.min(minY, p.y);
          maxY = Math.max(maxY, p.y);
        }
        frame.face = true;
        frame.cx = clamp((minX + maxX) / 2, 0, 1);
        frame.cy = clamp((minY + maxY) / 2, 0, 1);
        frame.height = clamp(maxY - minY, 0, 1);
        const matrix = res.facialTransformationMatrixes?.[0]?.data;
        if (matrix && matrix.length >= 11) Object.assign(frame, headAngles(Array.from(matrix)));
      }
      this.faceVisible = frame.face;

      if (this.pose && this.tick % 2 === 0) {
        const poseTs = Math.max(now, this.lastPoseTs + 1);
        this.lastPoseTs = poseTs;
        const pres = this.pose.detectForVideo(video, poseTs);
        const plm = pres.landmarks?.[0];
        if (plm && plm.length > 16) {
          frame.pose = true;
          const wrists = [plm[15], plm[16]].map((p) =>
            p && (p.visibility ?? 0) >= WRIST_VISIBLE && p.x >= 0 && p.x <= 1 && p.y >= 0 && p.y <= 1
              ? { x: p.x, y: p.y }
              : null
          );
          frame.handsVisible = wrists.some(Boolean);
          if (this.lastWrists && t > this.lastWrists.t) {
            const dt = t - this.lastWrists.t;
            const moves: number[] = [];
            wrists.forEach((w, i) => {
              const prev = this.lastWrists?.pts[i];
              if (w && prev) moves.push(Math.hypot(w.x - prev.x, w.y - prev.y) / dt);
            });
            if (moves.length && dt <= 1.5) frame.wristSpeed = Math.max(...moves);
          }
          this.lastWrists = { t, pts: wrists };
        }
      }
    } catch {
      // A dropped frame only lowers tracking quality; it never fabricates data.
    }
    this.tick += 1;
    this.frames.push(frame);
    this.flush();
  }
}
