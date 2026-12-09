"""Audio transcription service powered by faster-whisper.

Provides lazy model initialization, word-level timestamp alignment,
and robust handling of silence and corrupt files.
"""

from __future__ import annotations

import logging
import os
import threading

# PyAV >= 14 compatibility: faster-whisper calls av.open(..., metadata_errors="ignore"),
# which was deprecated and removed in recent PyAV versions. We wrap av.open to filter it.
try:
    import av

    _orig_av_open = av.open

    def _compat_av_open(*args, **kwargs):
        kwargs.pop("metadata_errors", None)
        return _orig_av_open(*args, **kwargs)

    av.open = _compat_av_open
except ImportError:
    pass

from app.models.audio import AudioSegment, WordTimestamp

logger = logging.getLogger(__name__)

# Default model configuration for fast local CPU inference
DEFAULT_MODEL_SIZE = os.getenv("WHISPER_MODEL_SIZE", "tiny")
DEFAULT_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
DEFAULT_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
DEFAULT_DOWNLOAD_ROOT = os.getenv("WHISPER_DOWNLOAD_ROOT", "").strip() or None
LOW_MEMORY_ALLOWED_MODELS = {"tiny", "tiny.en", "base", "base.en"}


class AudioTranscriber:
    """Thread-safe, lazily initialized transcription service using faster-whisper."""

    _instance: AudioTranscriber | None = None
    _lock = threading.Lock()
    _semaphore: threading.BoundedSemaphore | None = None

    def __init__(
        self,
        model_size: str | None = None,
        device: str | None = None,
        compute_type: str | None = None,
        download_root: str | None = None,
        cpu_threads: int | None = None,
    ) -> None:
        self.model_size = model_size or os.getenv("WHISPER_MODEL_SIZE", DEFAULT_MODEL_SIZE)
        self.device = device or os.getenv("WHISPER_DEVICE", DEFAULT_DEVICE)
        self.compute_type = compute_type or os.getenv("WHISPER_COMPUTE_TYPE", DEFAULT_COMPUTE_TYPE)
        self.download_root = (
            download_root
            if download_root is not None
            else (os.getenv("WHISPER_DOWNLOAD_ROOT", "").strip() or DEFAULT_DOWNLOAD_ROOT)
        )
        self.cpu_threads = cpu_threads
        self._model = None
        self._model_init_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> AudioTranscriber:
        """Singleton accessor to prevent loading multiple model instances into memory."""
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def get_semaphore(cls) -> threading.BoundedSemaphore:
        """Bounded semaphore preventing concurrent CPU/RAM exhaustion during transcription."""
        with cls._lock:
            if cls._semaphore is None:
                from app.config import load_settings

                limit = load_settings().max_concurrent_transcriptions
                cls._semaphore = threading.BoundedSemaphore(limit)
            return cls._semaphore

    @property
    def is_loaded(self) -> bool:
        """Return True if Whisper model weights are initialized in memory."""
        return self._model is not None

    def ensure_loaded(self) -> None:
        """Eagerly load Whisper model weights into memory."""
        self._get_model()

    def _get_model(self):
        """Lazily initialize the faster-whisper model on first actual transcription request."""
        if self._model is None:
            with self._model_init_lock:
                if self._model is None:
                    from faster_whisper import WhisperModel

                    from app.config import load_settings

                    cfg = load_settings()
                    if cfg.low_memory_mode and self.model_size not in LOW_MEMORY_ALLOWED_MODELS:
                        raise RuntimeError(
                            f"Model '{self.model_size}' exceeds LOW_MEMORY_MODE "
                            "limits (<=512MB RAM). Use 'tiny'/'base' or an external API."
                        )

                    threads = (
                        self.cpu_threads
                        if self.cpu_threads is not None
                        else cfg.whisper_cpu_threads
                    )
                    logger.info(
                        "Loading faster-whisper (size=%s, dev=%s, compute=%s, thr=%s, root=%s)...",
                        self.model_size,
                        self.device,
                        self.compute_type,
                        threads,
                        self.download_root or "default_hf_cache",
                    )
                    kwargs: dict[str, object] = {
                        "device": self.device,
                        "compute_type": self.compute_type,
                        "cpu_threads": threads,
                        "num_workers": 1,
                    }
                    if self.download_root:
                        os.makedirs(self.download_root, exist_ok=True)
                        kwargs["download_root"] = self.download_root

                    self._model = WhisperModel(self.model_size, **kwargs)
                    logger.info("faster-whisper model loaded successfully.")
        return self._model

    def transcribe(
        self,
        audio_path: str,
        language: str | None = "en",
    ) -> tuple[str, str, float, list[AudioSegment], list[WordTimestamp]]:
        """Transcribe an audio file and extract word-level timestamps.

        Args:
            audio_path: Local path to audio file on disk.
            language: Target language code or None for auto-detection.

        Returns:
            Tuple of (full_transcript, detected_language, language_probability, segments, words).

        Raises:
            RuntimeError: If transcription fails or audio cannot be decoded.
        """
        if not os.path.exists(audio_path):
            raise FileNotFoundError(f"Audio file not found: {audio_path}")

        model = self._get_model()

        try:
            segments_generator, info = model.transcribe(
                audio_path,
                beam_size=5,
                language=language,
                word_timestamps=True,
                condition_on_previous_text=False,
                vad_filter=True,
                vad_parameters=dict(min_silence_duration_ms=500),
            )

            all_segments: list[AudioSegment] = []
            all_words: list[WordTimestamp] = []
            transcript_parts: list[str] = []

            for seg in segments_generator:
                text_clean = seg.text.strip()
                if text_clean:
                    transcript_parts.append(text_clean)

                seg_words: list[WordTimestamp] = []
                if hasattr(seg, "words") and seg.words:
                    for w in seg.words:
                        word_clean = w.word.strip()
                        if word_clean:
                            word_obj = WordTimestamp(
                                word=word_clean,
                                start=round(float(w.start), 3),
                                end=round(float(w.end), 3),
                                probability=round(float(getattr(w, "probability", 1.0)), 4),
                            )
                            seg_words.append(word_obj)
                            all_words.append(word_obj)

                all_segments.append(
                    AudioSegment(
                        id=seg.id,
                        start=round(float(seg.start), 3),
                        end=round(float(seg.end), 3),
                        text=text_clean,
                        words=seg_words,
                    )
                )

            full_transcript = " ".join(transcript_parts)
            detected_lang = info.language or "en"
            lang_prob = round(float(info.language_probability or 1.0), 4)

            return full_transcript, detected_lang, lang_prob, all_segments, all_words

        except Exception as e:
            logger.error("Whisper transcription failed for %s: %s", audio_path, str(e))
            raise RuntimeError(f"Transcription processing failed: {e}") from e
