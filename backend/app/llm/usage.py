"""Persistence of LLM call metadata for quota/cost monitoring.

Only operational metadata is stored: provider, model, purpose, outcome, token counts and
latency. Prompts, candidate answers and model output are never written here.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from app.storage.database import Database, get_database

logger = logging.getLogger(__name__)


class LLMUsageRepository:
    """Append-only store for ``llm_usage`` rows."""

    def __init__(self, db: Database | None = None) -> None:
        self._db = db

    @property
    def db(self) -> Database:
        return self._db or get_database()

    def record(
        self,
        *,
        provider: str,
        model: str,
        purpose: str,
        outcome: str,
        error_type: str | None = None,
        status_code: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        latency_ms: int = 0,
        owner_id: str | None = None,
    ) -> None:
        """Insert one usage row. Failures are logged and swallowed: metering never breaks a call."""
        try:
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO llm_usage (
                        usage_id, created_at, provider, model, purpose, outcome, error_type,
                        status_code, input_tokens, output_tokens, latency_ms, owner_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"llm_{uuid.uuid4().hex[:16]}",
                        datetime.now(UTC).isoformat(),
                        provider,
                        model,
                        purpose[:64],
                        outcome,
                        error_type,
                        status_code,
                        input_tokens,
                        output_tokens,
                        int(latency_ms),
                        owner_id,
                    ),
                )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not record LLM usage (%s)", type(exc).__name__)

    def summary(self, since_iso: str | None = None) -> list[dict[str, Any]]:
        """Aggregate calls and tokens per provider/model/outcome, optionally since a timestamp."""
        sql = (
            "SELECT provider, model, outcome, COUNT(*) AS calls, "
            "COALESCE(SUM(input_tokens), 0) AS input_tokens, "
            "COALESCE(SUM(output_tokens), 0) AS output_tokens, "
            "COALESCE(AVG(latency_ms), 0) AS avg_latency_ms FROM llm_usage"
        )
        params: tuple[Any, ...] = ()
        if since_iso:
            sql += " WHERE created_at >= ?"
            params = (since_iso,)
        sql += " GROUP BY provider, model, outcome ORDER BY provider, model, outcome"
        with self.db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "provider": r["provider"],
                "model": r["model"],
                "outcome": r["outcome"],
                "calls": int(r["calls"]),
                "input_tokens": int(r["input_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "avg_latency_ms": round(float(r["avg_latency_ms"]), 1),
            }
            for r in rows
        ]
