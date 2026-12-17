"""In-process sliding-window rate limiter for authentication endpoints.

Scope: one process. The deployment runs a single Uvicorn worker (Render Free), so an
in-memory limiter is effective there. Multi-worker or multi-instance deployments need a
shared store (e.g. Redis); see docs/implementation/IMPLEMENTATION_PLAN.md.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class SlidingWindowRateLimiter:
    """Allow at most ``attempts`` hits per key within ``window_seconds``."""

    def __init__(self, max_keys: int = 50_000) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def hit(self, key: str, attempts: int, window_seconds: int) -> tuple[bool, int]:
        """Record an attempt. Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits.get(key)
            if bucket is None:
                if len(self._hits) >= self._max_keys:
                    self._evict(cutoff)
                bucket = deque()
                self._hits[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= attempts:
                retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def _evict(self, cutoff: float) -> None:
        stale = [k for k, b in self._hits.items() if not b or b[-1] <= cutoff]
        for k in stale:
            del self._hits[k]
        if len(self._hits) >= self._max_keys:
            # Still full of live keys: drop the oldest half to bound memory.
            for k in list(self._hits)[: self._max_keys // 2]:
                del self._hits[k]


auth_rate_limiter = SlidingWindowRateLimiter()
resume_upload_limiter = SlidingWindowRateLimiter()
question_generation_limiter = SlidingWindowRateLimiter()
