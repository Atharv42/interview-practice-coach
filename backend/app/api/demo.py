"""Read-only Safe Demo Mode endpoint exposing synthetic sample sessions & analytics."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.config import load_settings
from app.models.analytics import AnalyticsDashboardResponse
from app.models.audio import AudioMetrics, PauseDetail
from app.models.coaching import CoachingEvaluationResponse
from app.models.session import SessionDetailResponse
from app.pipeline.analytics import (
    compute_delivery_trends,
    compute_pca_and_clustering,
    extract_session_feature_vector,
)
from app.pipeline.coaching_engine import evaluate_coaching

router = APIRouter(prefix="/demo", tags=["Safe Demo Mode"])


class DemoOverviewResponse(BaseModel):
    """Read-only synthetic demonstration payload (does not access private DB records)."""

    is_demo: bool = True
    notice: str
    sample_session: SessionDetailResponse
    sample_coaching: CoachingEvaluationResponse
    sample_analytics: AnalyticsDashboardResponse


@router.get("/overview", response_model=DemoOverviewResponse, summary="Safe Demo Mode preview")
def get_demo_overview() -> DemoOverviewResponse:
    """Return synthetic sample session, coaching, and analytics without touching user data."""
    cfg = load_settings()
    if not cfg.demo_mode_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Safe demo mode is disabled in this environment.",
        )

    demo_transcript = (
        "At my previous company, our team was facing high latency spikes on the checkout API "
        "during peak traffic. My responsibility was to diagnose the bottleneck and stabilize "
        "p99 response times before the holiday launch. I profiled the database queries, "
        "implemented a Redis read-through cache, and introduced connection pooling. "
        "As a result, p99 latency dropped by 48% and we achieved 99.98% uptime."
    )
    demo_audio = AudioMetrics(
        total_duration_seconds=34.5,
        speaking_duration_seconds=30.2,
        total_words=61,
        words_per_minute=142.0,
        articulation_rate_wpm=158.0,
        filler_words_count=1,
        filler_words_ratio=0.016,
        filler_words_breakdown={"so": 1},
        pause_count=3,
        total_pause_duration_seconds=4.3,
        average_pause_duration_seconds=1.43,
        longest_pause_duration_seconds=1.8,
        pause_threshold_seconds=0.5,
        pauses=[
            PauseDetail(
                start=11.0,
                end=12.8,
                duration=1.8,
                preceding_word="traffic",
                following_word="my",
            )
        ],
    )

    sample_session = SessionDetailResponse(
        session_id="demo_sample_01",
        title="Tell me about a challenging performance bottleneck you resolved.",
        notes="Read-only synthetic sample session for staging preview.",
        created_at="2026-10-15T12:00:00+00:00",
        duration_seconds=34.5,
        language="en",
        has_audio=True,
        has_visual=False,
        transcript=demo_transcript,
        audio_metrics=demo_audio,
        audio_segments=[],
        audio_words=[],
        visual_metrics=None,
        feature_vector=extract_session_feature_vector(
            session_id="demo_sample_01",
            session_index=0,
            timestamp_iso="2026-10-15T12:00:00+00:00",
            audio_metrics=demo_audio,
            visual_metrics=None,
        ),
    )

    sample_coaching = evaluate_coaching(
        transcript=demo_transcript,
        question_prompt=sample_session.title,
        session_id="demo_sample_01",
        audio_metrics=demo_audio,
        visual_metrics=None,
    )

    demo_vectors = [
        extract_session_feature_vector(
            session_id=f"demo_sample_{i + 1:02d}",
            session_index=i,
            timestamp_iso=f"2026-10-1{i + 1}T12:00:00+00:00",
            audio_metrics=AudioMetrics(
                total_duration_seconds=40.0,
                speaking_duration_seconds=34.0,
                total_words=80 + i * 5,
                words_per_minute=126.0 + i * 7.0,
                articulation_rate_wpm=144.0 + i * 6.0,
                filler_words_count=max(1, 5 - i),
                filler_words_ratio=round(max(0.012, 0.055 - i * 0.012), 4),
                filler_words_breakdown={"um": max(1, 5 - i)},
                pause_count=4,
                total_pause_duration_seconds=6.0,
                average_pause_duration_seconds=1.5 - i * 0.1,
                longest_pause_duration_seconds=2.0,
                pause_threshold_seconds=0.5,
                pauses=[],
            ),
            visual_metrics=None,
        )
        for i in range(4)
    ]
    pca_res, clusters = compute_pca_and_clustering(demo_vectors)
    trends = compute_delivery_trends(demo_vectors)
    sample_analytics = AnalyticsDashboardResponse(
        total_sessions_analyzed=len(demo_vectors),
        pca=pca_res,
        clusters=clusters,
        trends=trends,
    )

    return DemoOverviewResponse(
        is_demo=True,
        notice=(
            "Safe Demo Mode: displaying synthetic example data only. "
            "No real candidate recordings or database rows are accessed, and nothing is persisted."
        ),
        sample_session=sample_session,
        sample_coaching=sample_coaching,
        sample_analytics=sample_analytics,
    )
