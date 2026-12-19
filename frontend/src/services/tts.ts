/**
 * Interviewer speech (text-to-speech) behind a provider-independent interface.
 *
 * The default provider is the browser's built-in Web Speech API (`speechSynthesis`): no server
 * cost, no audio leaves the device, voice quality depends on the operating system. A server
 * provider (e.g. a cloud TTS API) can implement the same interface later without touching the
 * interview UI. Speech is turn-based: the question is read, then the candidate answers; it is
 * not a real-time conversation. Starting to record interrupts the interviewer.
 */

export interface TtsProvider {
  readonly name: string;
  isSupported(): boolean;
  /** Speak text, replacing anything still being spoken. Resolves when speech ends or stops. */
  speak(text: string, options?: { rate?: number; lang?: string }): Promise<void>;
  /** Stop speaking immediately (interruption). */
  cancel(): void;
  isSpeaking(): boolean;
}

export class BrowserSpeechProvider implements TtsProvider {
  readonly name = "browser";

  isSupported(): boolean {
    return typeof window !== "undefined" && "speechSynthesis" in window && "SpeechSynthesisUtterance" in window;
  }

  speak(text: string, options: { rate?: number; lang?: string } = {}): Promise<void> {
    if (!this.isSupported() || !text.trim()) {
      return Promise.resolve();
    }
    const synth = window.speechSynthesis;
    synth.cancel();
    return new Promise((resolve) => {
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = options.lang ?? "en-US";
      utterance.rate = options.rate ?? 1;
      const preferred = synth
        .getVoices()
        .find((v) => v.lang.startsWith(utterance.lang.slice(0, 2)) && v.localService);
      if (preferred) {
        utterance.voice = preferred;
      }
      utterance.onend = () => resolve();
      utterance.onerror = () => resolve();
      synth.speak(utterance);
    });
  }

  cancel(): void {
    if (this.isSupported()) {
      window.speechSynthesis.cancel();
    }
  }

  isSpeaking(): boolean {
    return this.isSupported() && window.speechSynthesis.speaking;
  }
}

/** No-op provider used where speech is unavailable, so callers need no special cases. */
export class SilentProvider implements TtsProvider {
  readonly name = "none";
  isSupported(): boolean {
    return false;
  }
  speak(): Promise<void> {
    return Promise.resolve();
  }
  cancel(): void {}
  isSpeaking(): boolean {
    return false;
  }
}

const PREF_KEY = "ipc.readQuestionsAloud";

export function getTtsProvider(): TtsProvider {
  const browser = new BrowserSpeechProvider();
  return browser.isSupported() ? browser : new SilentProvider();
}

export function loadReadAloudPreference(): boolean {
  try {
    return window.localStorage.getItem(PREF_KEY) === "1";
  } catch {
    return false;
  }
}

export function saveReadAloudPreference(enabled: boolean): void {
  try {
    window.localStorage.setItem(PREF_KEY, enabled ? "1" : "0");
  } catch {
    // private mode: preference is per page load only
  }
}
