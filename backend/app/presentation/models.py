"""Schemas for presentation consent, windowed observations and their aggregate assessment."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CATEGORY_LABEL = "Professional Presentation & Non-verbal Communication"
PresentationContext = Literal["practice", "interview"]
AssessmentState = Literal["assessed", "not_assessed"]
NotAssessedReason = Literal[
    "camera_off",
    "consent_missing",
    "consent_withdrawn",
    "insufficient_sample",
    "face_not_visible",
    "low_tracking_quality",
    "pose_not_tracked",
]


class PresentationWindow(BaseModel):
    """Observations aggregated in the browser over one short window (about 2 seconds).

    Angles are head orientation in degrees (from the face mesh), not eye gaze. Positions and
    sizes are normalised to the video frame (0..1). Counts let the server weigh windows by
    how many frames were actually tracked.
    """

    model_config = ConfigDict(extra="forbid")

    t_start: float = Field(..., ge=0.0, le=7200.0)
    t_end: float = Field(..., ge=0.0, le=7210.0)
    frames: int = Field(..., ge=0, le=600)
    face_frames: int = Field(..., ge=0, le=600)
    pose_frames: int = Field(default=0, ge=0, le=600)
    yaw_deg: float | None = Field(default=None, ge=-90.0, le=90.0)
    pitch_deg: float | None = Field(default=None, ge=-90.0, le=90.0)
    roll_deg: float | None = Field(default=None, ge=-90.0, le=90.0)
    face_cx: float | None = Field(default=None, ge=0.0, le=1.0)
    face_cy: float | None = Field(default=None, ge=0.0, le=1.0)
    face_height: float | None = Field(default=None, ge=0.0, le=1.0)
    head_motion: float | None = Field(
        default=None, ge=0.0, le=10.0, description="Std-dev of face centre / face height"
    )
    hands_visible_frames: int = Field(default=0, ge=0, le=600)
    wrist_speed: float | None = Field(
        default=None, ge=0.0, le=50.0, description="Mean wrist speed, frame widths per second"
    )

    @model_validator(mode="after")
    def _consistent(self) -> PresentationWindow:
        if self.t_end <= self.t_start or self.t_end - self.t_start > 10.0:
            raise ValueError("window must have 0 < duration <= 10 seconds")
        if self.face_frames > self.frames or self.pose_frames > self.frames:
            raise ValueError("tracked frames cannot exceed sampled frames")
        if self.hands_visible_frames > self.pose_frames:
            raise ValueError("hands_visible_frames cannot exceed pose_frames")
        return self


class AnalyzerInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engine: str = Field(default="mediapipe-tasks-vision", max_length=64)
    version: str | None = Field(default=None, max_length=32)
    models: list[str] = Field(default_factory=list, max_length=4)
    sample_fps: float | None = Field(default=None, ge=0.0, le=60.0)


class PresentationSubmission(BaseModel):
    """What the browser sends with a recording when presentation analysis was switched on."""

    model_config = ConfigDict(extra="forbid")

    consent_id: str = Field(..., min_length=4, max_length=64)
    windows: list[PresentationWindow] = Field(default_factory=list, max_length=1800)
    analyzer: AnalyzerInfo | None = None


class ConsentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_version: str = Field(..., min_length=1, max_length=40)
    context: PresentationContext
    interview_id: str | None = Field(default=None, max_length=64)
    accepted: Literal[True] = Field(
        ..., description="Must be true: the candidate ticked the consent box"
    )


class ConsentView(BaseModel):
    consent_id: str
    context: PresentationContext
    interview_id: str | None = None
    policy_version: str
    granted_at: str
    withdrawn_at: str | None = None
    active: bool


class ConsentWithdrawResponse(BaseModel):
    consent: ConsentView
    erased_records: int = Field(
        0, description="Stored presentation summaries cleared because erase=true"
    )


class PolicyView(BaseModel):
    policy_version: str
    category: str = CATEGORY_LABEL
    title: str
    summary: list[str]
    retention: str
    analyzer: str


class PresentationDimension(BaseModel):
    key: Literal["framing", "head_orientation", "stability", "hands"]
    label: str
    state: AssessmentState
    reason: NotAssessedReason | None = None
    value: float | None = Field(default=None, description="Share of windows or a level (0..1)")
    level: str | None = Field(
        default=None, description="Descriptive band, e.g. within_typical_range / worth_reviewing"
    )
    observation: str
    uncertainty: Literal["low", "medium", "high"] | None = None


class PresentationAssessment(BaseModel):
    """Aggregate, descriptive presentation observations for one recording."""

    category: str = CATEGORY_LABEL
    state: AssessmentState
    reason: NotAssessedReason | None = None
    message: str | None = None
    consent_id: str | None = None
    policy_version: str | None = None
    observed_seconds: float = 0.0
    windows: int = 0
    tracking_quality: float | None = Field(default=None, ge=0.0, le=1.0)
    dimensions: list[PresentationDimension] = Field(default_factory=list)
    observations: list[str] = Field(default_factory=list)
    analyzer: AnalyzerInfo | None = None
    affects_semantic_scores: Literal[False] = False
    disclaimer: str = ""
