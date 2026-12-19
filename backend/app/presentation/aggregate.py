"""Server-side aggregation of browser presentation windows into descriptive observations.

Everything here is deterministic and descriptive. Thresholds describe common webcam-interview
framing conventions; they are coaching hints, not judgements of the person, and they never feed
semantic or rubric scores. Eye gaze is deliberately not estimated: "facing the camera" uses head
orientation only, which webcams measure far more reliably and which does not penalise people
who look at their notes, the screen, or away while thinking.
"""

from __future__ import annotations

from statistics import median

from app.presentation.models import (
    AnalyzerInfo,
    NotAssessedReason,
    PresentationAssessment,
    PresentationDimension,
    PresentationSubmission,
    PresentationWindow,
)

DISCLAIMER = (
    "Presentation observations are approximate geometric measurements from your camera, made "
    "in your browser: head orientation (not eye gaze), framing, steadiness and hand "
    "visibility/movement. They do not measure emotion, confidence, honesty, personality or "
    "ability, they are sensitive to lighting and camera placement, and they never change the "
    "content or rubric scores of your answers."
)

NOT_ASSESSED_MESSAGES: dict[str, str] = {
    "camera_off": "Presentation analysis was off for this recording.",
    "consent_missing": "Presentation analysis needs your consent; nothing was analysed or kept.",
    "consent_withdrawn": "You withdrew consent; presentation observations were not kept.",
    "insufficient_sample": "Too little camera data to describe presentation reliably.",
    "face_not_visible": "Your face was not visible to the camera for most of the recording.",
    "low_tracking_quality": "Camera tracking was too unreliable (lighting or position).",
    "pose_not_tracked": "Shoulders and hands were not in view, so hands were not described.",
}

# Sample size needed before anything is described.
MIN_OBSERVED_SECONDS = 10.0
MIN_FACE_WINDOWS = 3
MIN_FACE_PRESENCE = 0.5  # share of sampled frames with a face
MIN_TRACKING_QUALITY = 0.35

# Framing: face centred and at a typical head-and-shoulders size.
FRAME_CENTER_X_TOL = 0.2
FRAME_CENTER_Y = 0.45
FRAME_CENTER_Y_TOL = 0.25
FACE_HEIGHT_MIN = 0.15
FACE_HEIGHT_MAX = 0.65
FRAMING_TYPICAL = 0.7

# Head orientation: within this cone counts as facing the camera / screen.
FACING_YAW_DEG = 20.0
FACING_PITCH_DEG = 20.0
FACING_TYPICAL = 0.6

# Steadiness: std-dev of face centre relative to face height inside a window.
STEADY_MOTION = 0.06
RESTLESS_MOTION = 0.15

# Hands: descriptive only (no "right" amount of gesturing).
HANDS_VISIBLE_MIN = 0.15
WRIST_STILL = 0.05
WRIST_ANIMATED = 0.6


def not_assessed(
    reason: NotAssessedReason,
    consent_id: str | None = None,
    policy_version: str | None = None,
    analyzer: AnalyzerInfo | None = None,
    observed_seconds: float = 0.0,
    windows: int = 0,
    tracking_quality: float | None = None,
) -> PresentationAssessment:
    return PresentationAssessment(
        state="not_assessed",
        reason=reason,
        message=NOT_ASSESSED_MESSAGES[reason],
        consent_id=consent_id,
        policy_version=policy_version,
        analyzer=analyzer,
        observed_seconds=round(observed_seconds, 1),
        windows=windows,
        tracking_quality=tracking_quality,
        disclaimer=DISCLAIMER,
    )


def _uncertainty(quality: float, face_windows: int) -> str:
    if quality < 0.7 or face_windows < 5:
        return "high"
    if quality < 0.85 or face_windows < 15:
        return "medium"
    return "low"


def _share(flags: list[bool]) -> float:
    return round(sum(flags) / len(flags), 3) if flags else 0.0


def _framing(face: list[PresentationWindow], unc: str) -> PresentationDimension:
    measured = [w for w in face if None not in (w.face_cx, w.face_cy, w.face_height)]
    if not measured:
        return PresentationDimension(
            key="framing",
            label="Framing",
            state="not_assessed",
            reason="low_tracking_quality",
            observation="Face position could not be measured.",
        )
    ok, small, large, off = [], 0, 0, 0
    for w in measured:
        centred = (
            abs(w.face_cx - 0.5) <= FRAME_CENTER_X_TOL  # type: ignore[operator]
            and abs(w.face_cy - FRAME_CENTER_Y) <= FRAME_CENTER_Y_TOL  # type: ignore[operator]
        )
        sized = FACE_HEIGHT_MIN <= w.face_height <= FACE_HEIGHT_MAX  # type: ignore[operator]
        ok.append(centred and sized)
        small += w.face_height < FACE_HEIGHT_MIN  # type: ignore[operator]
        large += w.face_height > FACE_HEIGHT_MAX  # type: ignore[operator]
        off += not centred
    value = _share(ok)
    if value >= FRAMING_TYPICAL:
        level, text = "within_typical_range", "You stayed well framed for most of the recording."
    else:
        hints = []
        if off >= max(small, large):
            hints.append("re-centre the camera on your head and shoulders")
        if small > large and small:
            hints.append("sit a little closer or raise the camera")
        elif large:
            hints.append("sit a little further from the camera")
        level = "worth_reviewing"
        text = (
            f"Well framed in {value * 100:.0f}% of the recording; "
            + (" and ".join(hints) or "check camera placement")
            + "."
        )
    return PresentationDimension(
        key="framing",
        label="Framing",
        state="assessed",
        value=value,
        level=level,
        observation=text,
        uncertainty=unc,
    )


def _orientation(face: list[PresentationWindow], unc: str) -> PresentationDimension:
    measured = [w for w in face if w.yaw_deg is not None and w.pitch_deg is not None]
    if not measured:
        return PresentationDimension(
            key="head_orientation",
            label="Facing the camera (head orientation)",
            state="not_assessed",
            reason="low_tracking_quality",
            observation="Head orientation could not be measured.",
        )
    facing = [
        abs(w.yaw_deg) <= FACING_YAW_DEG and abs(w.pitch_deg) <= FACING_PITCH_DEG  # type: ignore[arg-type]
        for w in measured
    ]
    value = _share(facing)
    if value >= FACING_TYPICAL:
        level = "within_typical_range"
        text = f"Your head was oriented toward the camera for {value * 100:.0f}% of the time."
    else:
        level = "worth_reviewing"
        text = (
            f"Your head was oriented toward the camera for {value * 100:.0f}% of the time. "
            "If your notes or the question sit far to one side, move them next to the camera. "
            "Looking away while thinking is normal and is not counted against you."
        )
    return PresentationDimension(
        key="head_orientation",
        label="Facing the camera (head orientation)",
        state="assessed",
        value=value,
        level=level,
        observation=text,
        uncertainty=unc,
    )


def _stability(face: list[PresentationWindow], unc: str) -> PresentationDimension:
    motions = [w.head_motion for w in face if w.head_motion is not None]
    if not motions:
        return PresentationDimension(
            key="stability",
            label="Steadiness",
            state="not_assessed",
            reason="low_tracking_quality",
            observation="Head movement could not be measured.",
        )
    typical = float(median(motions))
    value = round(max(0.0, min(1.0, 1.0 - typical / (2 * RESTLESS_MOTION))), 3)
    if typical <= STEADY_MOTION:
        level, text = "within_typical_range", "Your position stayed steady and composed."
    elif typical <= RESTLESS_MOTION:
        level, text = "within_typical_range", "Natural, moderate movement while speaking."
    else:
        level = "worth_reviewing"
        text = (
            "Frequent shifts in position. A stable chair and a fixed camera help you appear "
            "settled on screen."
        )
    return PresentationDimension(
        key="stability",
        label="Steadiness",
        state="assessed",
        value=value,
        level=level,
        observation=text,
        uncertainty=unc,
    )


def _hands(windows: list[PresentationWindow], unc: str) -> PresentationDimension:
    pose_frames = sum(w.pose_frames for w in windows)
    if pose_frames == 0:
        return PresentationDimension(
            key="hands",
            label="Hands",
            state="not_assessed",
            reason="pose_not_tracked",
            observation=NOT_ASSESSED_MESSAGES["pose_not_tracked"],
        )
    visible = sum(w.hands_visible_frames for w in windows) / pose_frames
    speeds = [w.wrist_speed for w in windows if w.wrist_speed is not None and w.pose_frames]
    if visible < HANDS_VISIBLE_MIN or not speeds:
        return PresentationDimension(
            key="hands",
            label="Hands",
            state="assessed",
            value=round(visible, 3),
            level="mostly_out_of_view",
            observation=(
                "Your hands were mostly out of view, which is normal for desktop framing."
            ),
            uncertainty=unc,
        )
    typical = float(median(speeds))
    if typical < WRIST_STILL:
        level, text = "still", "Hands were visible and mostly still."
    elif typical <= WRIST_ANIMATED:
        level, text = "moderate", "Hands were visible with moderate, natural movement."
    else:
        level = "animated"
        text = (
            "Hands were visible and moved a lot; if that is distracting on camera, rest them "
            "between points."
        )
    return PresentationDimension(
        key="hands",
        label="Hands",
        state="assessed",
        value=round(visible, 3),
        level=level,
        observation=text,
        uncertainty=unc,
    )


def aggregate_presentation(
    submission: PresentationSubmission, policy_version: str | None = None
) -> PresentationAssessment:
    """Aggregate consented windows into an assessment (or a not-assessed result with reason)."""
    windows = sorted(submission.windows, key=lambda w: w.t_start)
    analyzer = submission.analyzer
    observed = sum(w.t_end - w.t_start for w in windows)
    frames = sum(w.frames for w in windows)
    face_frames = sum(w.face_frames for w in windows)
    face_windows = [w for w in windows if w.face_frames > 0]
    quality = round(face_frames / frames, 3) if frames else 0.0
    base = {
        "consent_id": submission.consent_id,
        "policy_version": policy_version,
        "analyzer": analyzer,
        "observed_seconds": observed,
        "windows": len(windows),
        "tracking_quality": quality if frames else None,
    }

    if observed < MIN_OBSERVED_SECONDS or frames == 0:
        return not_assessed("insufficient_sample", **base)
    if quality < MIN_TRACKING_QUALITY and face_frames > 0:
        return not_assessed("low_tracking_quality", **base)
    if quality < MIN_FACE_PRESENCE:
        return not_assessed("face_not_visible", **base)
    if len(face_windows) < MIN_FACE_WINDOWS:
        return not_assessed("insufficient_sample", **base)

    unc = _uncertainty(quality, len(face_windows))
    dims = [
        _framing(face_windows, unc),
        _orientation(face_windows, unc),
        _stability(face_windows, unc),
        _hands(windows, unc),
    ]
    observations = [d.observation for d in dims if d.state == "assessed"]
    if unc == "high":
        observations.append(
            "Tracking was patchy, so treat these observations as rough indications."
        )
    return PresentationAssessment(
        state="assessed",
        consent_id=submission.consent_id,
        policy_version=policy_version,
        observed_seconds=round(observed, 1),
        windows=len(windows),
        tracking_quality=quality,
        dimensions=dims,
        observations=observations,
        analyzer=analyzer,
        disclaimer=DISCLAIMER,
    )
