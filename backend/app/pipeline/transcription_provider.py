"""Transcription provider abstraction supporting local Whisper and optional external APIs."""

from __future__ import annotations

import logging
import os
from typing import Protocol

import httpx

from app.config import Settings, load_settings
from app.models.audio import AudioSegment, WordTimestamp
from app.pipeline.audio_transcriber import AudioTranscriber

logger = logging.getLogger(__name__)


class TranscriptionUnavailableError(RuntimeError):
    """Raised when no transcription provider is enabled or an external provider fails."""


class TranscriptionProvider(Protocol):
    """Common transcription interface returning transcript, language, segments, and words."""

    def transcribe(
        self,
        audio_path: str,
        language: str | None = "en",
    ) -> tuple[str, str, float, list[AudioSegment], list[WordTimestamp]]: ...


class ExternalTranscriptionProvider:
    """OpenAI-compatible /audio/transcriptions REST client (e.g. Groq Free Whisper API)."""

    def __init__(
        self,
        api_url: str,
        api_key: str,
        model: str,
        timeout_seconds: int = 45,
    ) -> None:
        self.api_url = api_url
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds

    def transcribe(
        self,
        audio_path: str,
        language: str | None = "en",
    ) -> tuple[str, str, float, list[AudioSegment], list[WordTimestamp]]:
        """Send transient audio file to configured OpenAI-compatible transcription API."""
        if not os.path.exists(audio_path):
            raise FileNotFoundError(f"Audio file not found: {audio_path}")
        if not self.api_key:
            raise TranscriptionUnavailableError("External transcription API key is not configured.")

        filename = os.path.basename(audio_path)
        data: dict[str, object] = {
            "model": self.model,
            "response_format": "verbose_json",
        }
        if language:
            data["language"] = language

        try:
            with open(audio_path, "rb") as audio_fp:
                files = {"file": (filename, audio_fp, "application/octet-stream")}
                # Request word and segment timestamps when supported
                form_items: list[tuple[str, str]] = [
                    ("model", self.model),
                    ("response_format", "verbose_json"),
                    ("timestamp_granularities[]", "word"),
                    ("timestamp_granularities[]", "segment"),
                ]
                if language:
                    form_items.append(("language", language))

                with httpx.Client(timeout=float(self.timeout_seconds)) as client:
                    response = client.post(
                        self.api_url,
                        headers={"Authorization": f"Bearer {self.api_key}"},
                        data=form_items,
                        files=files,
                    )

            if response.status_code >= 400:
                logger.warning(
                    "External transcription provider returned HTTP %s", response.status_code
                )
                raise TranscriptionUnavailableError(
                    f"External transcription service returned HTTP {response.status_code}."
                )

            payload = response.json()
        except TranscriptionUnavailableError:
            raise
        except httpx.HTTPError as exc:
            logger.warning("External transcription request failed: %s", type(exc).__name__)
            raise TranscriptionUnavailableError(
                "External transcription provider is currently unreachable."
            ) from exc
        except Exception as exc:
            logger.warning("External transcription parsing failed: %s", type(exc).__name__)
            raise TranscriptionUnavailableError(
                "External transcription provider returned an invalid response."
            ) from exc

        transcript = str(payload.get("text", "") or "").strip()
        detected_lang = str(payload.get("language") or language or "en")

        raw_segments = payload.get("segments") or []
        raw_words = payload.get("words") or []

        words: list[WordTimestamp] = []
        for item in raw_words:
            word_text = str(item.get("word", "")).strip()
            if word_text:
                words.append(
                    WordTimestamp(
                        word=word_text,
                        start=max(0.0, round(float(item.get("start", 0.0)), 3)),
                        end=max(0.0, round(float(item.get("end", 0.0)), 3)),
                        probability=1.0,
                    )
                )

        segments: list[AudioSegment] = []
        for idx, seg in enumerate(raw_segments):
            seg_text = str(seg.get("text", "")).strip()
            seg_start = max(0.0, round(float(seg.get("start", 0.0)), 3))
            seg_end = max(seg_start, round(float(seg.get("end", seg_start)), 3))
            seg_words = [w for w in words if seg_start <= w.start <= seg_end]
            segments.append(
                AudioSegment(
                    id=int(seg.get("id", idx)),
                    start=seg_start,
                    end=seg_end,
                    text=seg_text,
                    words=seg_words,
                )
            )

        # If provider returned segments without word-level timestamps, derive approximate spans
        if not words and segments:
            for seg in segments:
                tokens = [tok for tok in seg.text.split() if tok.strip()]
                if not tokens:
                    continue
                span = max(0.05, seg.end - seg.start)
                step = span / len(tokens)
                for i, tok in enumerate(tokens):
                    w_start = round(seg.start + i * step, 3)
                    w_end = round(seg.start + (i + 1) * step, 3)
                    words.append(WordTimestamp(word=tok, start=w_start, end=w_end, probability=1.0))

        return transcript, detected_lang, 1.0, segments, words


def resolve_transcription_service(settings: Settings | None = None) -> TranscriptionProvider:
    """Resolve active transcription provider from env config without fabricating results."""
    cfg = settings or load_settings()
    mode = cfg.transcription_provider

    if mode == "external":
        if not cfg.external_transcription_configured:
            raise TranscriptionUnavailableError(
                "TRANSCRIPTION_PROVIDER=external is set, but TRANSCRIPTION_API_KEY is missing."
            )
        return ExternalTranscriptionProvider(
            api_url=cfg.transcription_api_url,
            api_key=cfg.transcription_api_key,
            model=cfg.transcription_api_model,
            timeout_seconds=cfg.transcription_timeout_seconds,
        )

    if mode == "auto" and cfg.external_transcription_configured:
        return ExternalTranscriptionProvider(
            api_url=cfg.transcription_api_url,
            api_key=cfg.transcription_api_key,
            model=cfg.transcription_api_model,
            timeout_seconds=cfg.transcription_timeout_seconds,
        )

    if not cfg.enable_local_whisper:
        raise TranscriptionUnavailableError(
            "Local Whisper is disabled (ENABLE_LOCAL_WHISPER=false) and no external "
            "TRANSCRIPTION_API_KEY is configured."
        )

    return AudioTranscriber.get_instance()
