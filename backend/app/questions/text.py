"""Text normalisation and duplicate detection (exact + token Jaccard; embeddings deferred)."""

from __future__ import annotations

import re

_STOP = frozenset(
    "a an and are as at be by can describe did do does explain for from give had has have how "
    "i in is it me of on or our please share so tell that the this to us was we were what when "
    "where which who why will with would you your".split()
)
_TOKEN = re.compile(r"[a-z0-9+#]+")
NEAR_DUPLICATE_THRESHOLD = 0.8


def normalize(text: str) -> str:
    return " ".join(_TOKEN.findall(text.lower()))


def tokens(text: str) -> frozenset[str]:
    return frozenset(t for t in _TOKEN.findall(text.lower()) if t not in _STOP)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def duplicate_of(text: str, existing: list[tuple[str, str]]) -> tuple[str, str] | None:
    """Return (kind, existing_id) when ``text`` repeats one of ``existing`` (id, text) pairs."""
    norm = normalize(text)
    toks = tokens(text)
    for existing_id, other in existing:
        if normalize(other) == norm:
            return "exact_duplicate", existing_id
        if jaccard(toks, tokens(other)) >= NEAR_DUPLICATE_THRESHOLD:
            return "near_duplicate", existing_id
    return None
