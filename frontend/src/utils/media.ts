/**
 * Helpers for safe microphone and webcam acquisition over HTTPS / secure contexts.
 */

export interface MediaInitResult {
  stream: MediaStream | null;
  hasCamera: boolean;
  hasMic: boolean;
  error: string | null;
}

export async function requestPracticeMediaStream(): Promise<MediaInitResult> {
  if (typeof window !== "undefined" && !window.isSecureContext) {
    return {
      stream: null,
      hasCamera: false,
      hasMic: false,
      error:
        "Live microphone and camera capture requires HTTPS (or localhost). " +
        "Access this site over HTTPS or use the Upload Audio File option.",
    };
  }

  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
    return {
      stream: null,
      hasCamera: false,
      hasMic: false,
      error:
        "Browser media devices API is unavailable. Ensure HTTPS is enabled and permissions are allowed, " +
        "or upload a pre-recorded audio file.",
    };
  }

  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: true,
      video: { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: "user" },
    });
    return {
      stream,
      hasCamera: stream.getVideoTracks().length > 0,
      hasMic: stream.getAudioTracks().length > 0,
      error: null,
    };
  } catch {
    try {
      const audioStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      return {
        stream: audioStream,
        hasCamera: false,
        hasMic: audioStream.getAudioTracks().length > 0,
        error: null,
      };
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      return {
        stream: null,
        hasCamera: false,
        hasMic: false,
        error: `Could not access microphone/camera (${msg}). Check browser permissions or upload an audio file.`,
      };
    }
  }
}
