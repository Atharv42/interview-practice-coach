"""Payload minimisation helpers applied before any candidate text leaves the server."""

from __future__ import annotations

import re

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Phone-like runs: optional +country, 8+ digits allowing spaces, dots, dashes, parentheses.
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")
_URL_WITH_HANDLE = re.compile(r"https?://(?:www\.)?(?:linkedin|github)\.com/[^\s]+", re.IGNORECASE)


def redact_pii(text: str) -> str:
    """Replace e-mail addresses, phone numbers and profile URLs with placeholders."""
    text = _EMAIL.sub("[email]", text)
    text = _URL_WITH_HANDLE.sub("[profile-url]", text)

    def _phone(match: re.Match[str]) -> str:
        digits = sum(ch.isdigit() for ch in match.group(0))
        # Year ranges like "2019 - 2023" have 8 digits; real phone numbers have 10+.
        return "[phone]" if digits >= 10 else match.group(0)

    return _PHONE.sub(_phone, text)
