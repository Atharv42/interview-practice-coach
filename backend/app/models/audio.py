"""Pydantic schemas for audio transcription, timestamps, and delivery metrics."""

from typing import Literal

from pydantic import BaseModel, Field


class WordTimestamp(BaseModel):
    """Word-level alignment timestamp."""

    word: str = Field(..., description="Spoken word token")
    start: float = Field(..., ge=0.0, description="Start time in seconds")
    end: float = Field(..., ge=0.0, description="End time in seconds")
    probability: float = Field(default=1.0, ge=0.0, le=1.0, description="Confidence probability")


class AudioSegment(BaseModel):
    """Speech segment returned by transcription."""

    id: int = Field(..., description="Segment identifier")
    start: float = Field(..., ge=0.0, description="Segment start time in seconds")
    end: float = Field(..., ge=0.0, description="Segment end time in seconds")
    text: str = Field(..., description="Segment transcription text")
    words: list[WordTimestamp] = Field(default_factory=list, description="Word timestamps")


class PauseDetail(BaseModel):
    """Details of an individual detected pause."""

    start: float = Field(..., ge=0.0, description="Pause start timestamp in seconds")
    end: float = Field(..., ge=0.0, description="Pause end timestamp in seconds")
    duration: float = Field(..., ge=0.0, description="Pause duration in seconds")
    preceding_word: str | None = Field(None, description="Word preceding the pause")
    following_word: str | None = Field(None, description="Word following the pause")


class MetricState(BaseModel):
    """Whether a delivery metric was measured, and why not when it was not."""

    state: Literal["assessed", "not_assessed"] = Field(..., description="Measurement state")
    reason: str | None = Field(
        None,
        description=(
            "Why the metric is not assessed: no_speech, insufficient_sample, "
            "provider_did_not_report_confidence, audio_not_decodable"
        ),
    )


class TranscriptConfidence(BaseModel):
    """Transcription certainty indicators (word probabilities reported by the speech model)."""

    mean_word_probability: float = Field(..., ge=0.0, le=1.0)
    low_confidence_word_ratio: float = Field(..., ge=0.0, le=1.0)
    low_confidence_threshold: float = Field(..., ge=0.0, le=1.0)


class AudioQuality(BaseModel):
    """Signal-level recording quality observations (not a judgement of the speaker)."""

    clipping_ratio: float = Field(..., ge=0.0, le=1.0, description="Share of clipped samples")
    peak_dbfs: float = Field(..., description="Peak level in dBFS")
    rms_dbfs: float = Field(..., description="Overall RMS level in dBFS")
    noise_floor_dbfs: float = Field(..., description="Level of the quietest 10% of frames")
    estimated_snr_db: float = Field(..., description="Speech level minus noise floor in dB")
    warnings: list[str] = Field(
        default_factory=list, description="clipping, too_quiet, background_noise"
    )


class AudioMetrics(BaseModel):
    """Calculated acoustic delivery metrics."""

    total_duration_seconds: float = Field(
        ..., ge=0.0, description="Total audio recording duration in seconds"
    )
    speaking_duration_seconds: float = Field(
        ..., ge=0.0, description="Active speech duration (total duration minus pauses)"
    )
    total_words: int = Field(..., ge=0, description="Total number of words spoken")
    words_per_minute: float = Field(
        ..., ge=0.0, description="Speaking pace in words per minute (WPM)"
    )
    articulation_rate_wpm: float = Field(
        ..., ge=0.0, description="Speaking pace excluding pauses (words / speaking duration)"
    )
    filler_words_count: int = Field(..., ge=0, description="Total count of filler words detected")
    filler_words_ratio: float = Field(
        ..., ge=0.0, le=1.0, description="Ratio of filler words to total words spoken"
    )
    filler_words_breakdown: dict[str, int] = Field(
        default_factory=dict, description="Frequency counts for each detected filler word"
    )
    pause_count: int = Field(..., ge=0, description="Number of detected pauses")
    total_pause_duration_seconds: float = Field(
        ..., ge=0.0, description="Sum of all pause durations in seconds"
    )
    average_pause_duration_seconds: float = Field(
        ..., ge=0.0, description="Average duration per pause in seconds"
    )
    longest_pause_duration_seconds: float = Field(
        ..., ge=0.0, description="Longest single pause duration in seconds"
    )
    pause_threshold_seconds: float = Field(
        ..., ge=0.1, description="Threshold in seconds used to define a pause"
    )
    pauses: list[PauseDetail] = Field(
        default_factory=list, description="Detailed list of detected pause intervals"
    )
    silence_ratio: float | None = Field(
        None, ge=0.0, le=1.0, description="Share of the recording spent in pauses"
    )
    filler_detection: str = Field(
        default="contextual_v1",
        description="Filler rules: contextual_v1 counts like/so/right only in filler positions",
    )
    transcript_confidence: TranscriptConfidence | None = Field(
        None, description="Word-probability indicators, when the speech model reports them"
    )
    audio_quality: AudioQuality | None = Field(
        None, description="Recording quality observations, when the audio could be decoded"
    )
    metric_states: dict[str, MetricState] = Field(
        default_factory=dict,
        description="pace, fillers, pauses, transcript_confidence, audio_quality",
    )


class AudioAnalysisResponse(BaseModel):
    """Complete response returned by the audio processing pipeline."""

    filename: str = Field(..., description="Original uploaded filename")
    transcript: str = Field(..., description="Full consolidated transcript")
    language: str = Field(default="en", description="Detected language code")
    language_probability: float = Field(
        default=1.0, ge=0.0, le=1.0, description="Language detection confidence"
    )
    metrics: AudioMetrics = Field(..., description="Calculated delivery metrics")
    segments: list[AudioSegment] = Field(
        default_factory=list, description="Transcribed audio segments"
    )
    words: list[WordTimestamp] = Field(
        default_factory=list, description="Consolidated word timestamps"
    )
