"""Signal-level recording quality checks: clipping, level and background noise.

These describe the recording, not the speaker. They are used to warn the candidate (for
example "the microphone is clipping") and to qualify how far the transcript-based metrics can
be trusted. Decoding uses PyAV, which faster-whisper already depends on; any decoding failure
returns ``None`` so callers report ``audio_quality`` as not_assessed instead of guessing.
"""

from __future__ import annotations

import logging
import math

import numpy as np

from app.models.audio import AudioQuality

logger = logging.getLogger(__name__)

ANALYSIS_SAMPLE_RATE = 16000
FRAME_SECONDS = 0.05
CLIPPING_LEVEL = 0.99
# Thresholds for warnings. Deliberately lenient: they flag recordings that are hard to
# transcribe, not imperfect home-office audio.
CLIPPING_WARN_RATIO = 0.01
TOO_QUIET_RMS_DBFS = -45.0
NOISE_WARN_SNR_DB = 10.0
MAX_ANALYSIS_SECONDS = 600


def _dbfs(value: float) -> float:
    return round(20.0 * math.log10(max(value, 1e-6)), 1)


def decode_mono(path: str, max_seconds: int = MAX_ANALYSIS_SECONDS) -> np.ndarray | None:
    """Decode an audio file to mono float32 samples in [-1, 1] at 16 kHz."""
    try:
        import av

        chunks: list[np.ndarray] = []
        total = 0
        limit = max_seconds * ANALYSIS_SAMPLE_RATE
        with av.open(path) as container:
            stream = next((s for s in container.streams if s.type == "audio"), None)
            if stream is None:
                return None
            resampler = av.AudioResampler(format="flt", layout="mono", rate=ANALYSIS_SAMPLE_RATE)
            for frame in container.decode(stream):
                for out in resampler.resample(frame):
                    arr = out.to_ndarray().reshape(-1).astype(np.float32)
                    chunks.append(arr)
                    total += arr.size
                if total >= limit:
                    break
        if not chunks:
            return None
        return np.concatenate(chunks)[:limit]
    except Exception as exc:  # corrupt or unsupported container: quality is not assessed
        logger.info("Audio quality decode skipped: %s", exc)
        return None


def analyze_samples(samples: np.ndarray) -> AudioQuality | None:
    """Compute quality observations from mono float samples."""
    if samples is None or samples.size < int(ANALYSIS_SAMPLE_RATE * 0.5):
        return None
    samples = np.clip(samples.astype(np.float64), -1.0, 1.0)
    abs_samples = np.abs(samples)
    peak = float(abs_samples.max())
    rms = float(np.sqrt(np.mean(samples**2)))
    clipping_ratio = float(np.mean(abs_samples >= CLIPPING_LEVEL))

    frame = int(ANALYSIS_SAMPLE_RATE * FRAME_SECONDS)
    n_frames = samples.size // frame
    frame_rms = np.sqrt(np.mean(samples[: n_frames * frame].reshape(n_frames, frame) ** 2, axis=1))
    ordered = np.sort(frame_rms)
    tenth = max(1, n_frames // 10)
    noise_floor = float(np.mean(ordered[:tenth]))
    speech_level = float(np.mean(ordered[-tenth:]))

    noise_dbfs = _dbfs(noise_floor)
    snr = round(_dbfs(speech_level) - noise_dbfs, 1)
    rms_dbfs = _dbfs(rms)
    warnings: list[str] = []
    if clipping_ratio >= CLIPPING_WARN_RATIO:
        warnings.append("clipping")
    if rms_dbfs <= TOO_QUIET_RMS_DBFS:
        warnings.append("too_quiet")
    elif snr < NOISE_WARN_SNR_DB:
        warnings.append("background_noise")
    return AudioQuality(
        clipping_ratio=round(clipping_ratio, 4),
        peak_dbfs=_dbfs(peak),
        rms_dbfs=rms_dbfs,
        noise_floor_dbfs=noise_dbfs,
        estimated_snr_db=snr,
        warnings=warnings,
    )


def analyze_audio_quality(path: str) -> AudioQuality | None:
    """Decode ``path`` and return quality observations, or None when it cannot be decoded."""
    samples = decode_mono(path)
    if samples is None:
        return None
    return analyze_samples(samples)
