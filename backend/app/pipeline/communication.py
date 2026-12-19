"""One entry point for deterministic communication metrics of a recorded answer.

Combines transcript-based delivery metrics (pace, pauses, fillers, confidence) with
signal-level recording quality, using the thresholds configured in settings. These metrics are
observations about delivery; they never feed semantic (content) scores.
"""

from __future__ import annotations

from app.config import load_settings
from app.models.audio import AudioMetrics, WordTimestamp
from app.pipeline.audio_features import DEFAULT_PAUSE_THRESHOLD_SECONDS, compute_audio_metrics
from app.pipeline.audio_quality import analyze_audio_quality


def measure_recording(
    *,
    words: list[WordTimestamp],
    total_duration: float,
    audio_path: str | None = None,
    pause_threshold_seconds: float = DEFAULT_PAUSE_THRESHOLD_SECONDS,
) -> AudioMetrics:
    """Compute communication metrics; ``audio_path`` enables recording-quality checks."""
    settings = load_settings()
    quality = analyze_audio_quality(audio_path) if audio_path else None
    return compute_audio_metrics(
        words=words,
        total_audio_duration=total_duration,
        pause_threshold_seconds=pause_threshold_seconds,
        audio_quality=quality,
        min_assess_words=settings.voice_min_assess_words,
        min_assess_seconds=settings.voice_min_assess_seconds,
    )
