"""API endpoints for visual delivery metrics and client-side tracking capabilities."""

from typing import Any

from fastapi import APIRouter, status

from app.models.visual import (
    VisualAnalysisRequest,
    VisualAnalysisResponse,
    VisualMetrics,
)
from app.pipeline.visual_features import (
    ETHICAL_DISCLAIMER_TEXT,
    compute_visual_metrics,
)
from app.presentation.consent import POLICY_VERSION
from app.presentation.models import CATEGORY_LABEL

router = APIRouter(prefix="/visual", tags=["Visual Pipeline"])


def generate_objective_observations(metrics: VisualMetrics) -> list[str]:
    """Generate objective, non-judgmental observations based on geometric measurements."""
    observations: list[str] = []

    # Eye gaze is not reported (WP9): it is unreliable on webcams and penalises people who
    # look at notes or away while thinking. Head orientation lives in /api/v2 presentation.
    if metrics.face_detected_ratio <= 0.5:
        observations.append("Face visibility was limited during this session.")

    # Head stability observation
    if metrics.head_stability_score >= 0.85:
        observations.append("Head position remained relatively steady across the session.")
    elif metrics.head_stability_score >= 0.6:
        observations.append("Moderate head movement observed across the session.")
    else:
        observations.append(
            "Frequent head repositioning recorded. Consider checking camera positioning."
        )

    # Hand gesture observation
    if metrics.hands_visible_ratio > 0.3:
        gpm = metrics.hand_gestures_per_minute
        observations.append(
            f"Hand movement frequency: approximately {gpm:.1f} gesture episodes per minute."
        )
    else:
        observations.append(
            "Hands were mostly outside camera view, which is normal for standard desktop framing."
        )

    return observations


@router.post(
    "/analyze",
    response_model=VisualAnalysisResponse,
    status_code=status.HTTP_200_OK,
    summary="Compute objective visual delivery metrics from landmark timeseries",
    description=(
        "Analyzes client-side extracted facial and pose landmark coordinates. "
        "Calculates head stability and hand gesture frequency (legacy v1; the gaze field is "
        "deprecated and not used for feedback). "
        "Strictly privacy-preserving: raw video is never sent or stored."
    ),
)
def analyze_visual_stream(payload: VisualAnalysisRequest) -> VisualAnalysisResponse:
    """Analyze geometric landmark frames and produce visual delivery metrics."""
    metrics = compute_visual_metrics(
        frames=payload.frames,
        known_duration_seconds=payload.recording_duration_seconds,
    )
    observations = generate_objective_observations(metrics)

    return VisualAnalysisResponse(
        status="success",
        metrics=metrics,
        recommendations=observations,
    )


@router.get(
    "/capabilities",
    summary="Get visual tracking capabilities and privacy specifications",
)
def get_visual_capabilities() -> dict[str, Any]:
    """Return supported visual measurement capabilities and ethical boundaries."""
    return {
        "privacy_model": "client_side_processing",
        "raw_video_retention": "none",
        "beta_status": "experimental_geometric_proxies",
        "client_landmark_extraction_bundled": True,
        "consent_required": True,
        "category": CATEGORY_LABEL,
        "supported_features": [
            "head_orientation",
            "framing",
            "head_stability",
            "hand_visibility_and_movement",
        ],
        "deprecated_features": ["approximate_gaze_direction"],
        "analyzer": "@mediapipe/tasks-vision (face landmarker + pose landmarker lite), in-browser",
        "consent_policy_version": POLICY_VERSION,
        "ethical_design": {
            "disclaimer": ETHICAL_DISCLAIMER_TEXT,
            "prohibited_features": [
                "eye_gaze_scoring",
                "emotion_recognition",
                "confidence_scoring",
                "honesty_detection",
                "personality_assessment",
                "likeability_rating",
            ],
        },
    }
