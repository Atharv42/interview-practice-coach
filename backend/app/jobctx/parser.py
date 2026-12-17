"""Deterministic job-description parsing.

Everything reported comes straight from the text: responsibilities and requirement lines are
copied, skills are matched against the shared skill vocabulary. Company facts are never looked
up or invented; statements taken from the JD or typed by the candidate are labelled
``verified = False`` because nothing has checked them against an external source.
"""

from __future__ import annotations

import re
from typing import Any

from app.skills import find_skills

_HEADINGS: dict[str, tuple[str, ...]] = {
    "responsibilities": (
        "responsibilities",
        "key responsibilities",
        "job responsibilities",
        "roles and responsibilities",
        "what you will do",
        "what youll do",
        "what you ll do",
        "your role",
        "the role",
        "duties",
        "day to day",
        "in this role you will",
    ),
    "required": (
        "requirements",
        "required skills",
        "required qualifications",
        "minimum qualifications",
        "basic qualifications",
        "qualifications",
        "must have",
        "must haves",
        "what we are looking for",
        "what were looking for",
        "what we re looking for",
        "what you need",
        "what you will need",
        "who you are",
        "skills required",
        "eligibility",
    ),
    "preferred": (
        "preferred",
        "preferred qualifications",
        "preferred skills",
        "nice to have",
        "nice to haves",
        "good to have",
        "bonus",
        "bonus points",
        "desirable",
        "pluses",
    ),
    "company": (
        "about us",
        "about the company",
        "who we are",
        "company overview",
        "about the team",
        "our company",
    ),
    "other": ("benefits", "perks", "what we offer", "compensation", "how to apply"),
}
_LOOKUP = {p: s for s, phrases in _HEADINGS.items() for p in phrases}
_BULLET = re.compile(r"^\s*(?:[-*•·▪◦●‣–]|\d+[.)])\s+")
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|to)?\s*(?:\d{1,2})?\s*\+?\s*years?", re.IGNORECASE)
_SENIORITY = (
    ("staff", re.compile(r"\b(staff|principal|architect|head of|director)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|lead)\b", re.I)),
    ("junior", re.compile(r"\b(junior|jr\.?|intern|graduate|entry[- ]level|fresher)\b", re.I)),
)
MAX_ITEMS = 30


def _heading(line: str) -> tuple[str | None, str]:
    """Return (section, remainder) when the line is a heading, optionally 'Heading: text'."""
    head, _, rest = line.partition(":")
    cleaned = " ".join(re.sub(r"[^a-z ]+", " ", head.lower().replace("&", " and ")).split())
    section = _LOOKUP.get(cleaned) if cleaned and len(cleaned.split()) <= 7 else None
    return section, rest.strip() if section else ""


def _strip(line: str) -> str:
    return _BULLET.sub("", line).strip()


def seniority_hint(*texts: str | None) -> str | None:
    for level, pattern in _SENIORITY:
        if any(t and pattern.search(t) for t in texts):
            return level
    return None


def parse_job_description(
    jd_text: str | None, role_title: str = "", company_notes: str | None = None
) -> dict[str, Any]:
    text = jd_text or ""
    buckets: dict[str, list[str]] = {k: [] for k in ("intro", *_HEADINGS)}
    current = "intro"
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        section, rest = _heading(line)
        if section:
            current = section
            if rest:
                buckets[current].append(rest)
            continue
        buckets[current].append(line)

    responsibilities = [_strip(x)[:300] for x in buckets["responsibilities"]]
    if not responsibilities and not any(buckets[k] for k in ("required", "preferred")):
        # No recognised headings: fall back to bullet lines of the whole JD.
        responsibilities = [_strip(x)[:300] for x in buckets["intro"] if _BULLET.match(x)]
    required_text = "\n".join(buckets["required"])
    preferred_text = "\n".join(buckets["preferred"])
    required_skills = find_skills(required_text)
    preferred_skills = [s for s in find_skills(preferred_text) if s not in required_skills]
    mentioned = [
        s for s in find_skills(text) if s not in required_skills and s not in preferred_skills
    ]
    years = [int(m.group(1)) for m in _YEARS.finditer(required_text or text)]

    company_facts = [
        {"text": _strip(x)[:300], "source": "job_description", "verified": False}
        for x in buckets["company"][:10]
    ]
    for line in (company_notes or "").splitlines():
        if line.strip():
            company_facts.append(
                {"text": _strip(line)[:300], "source": "user_notes", "verified": False}
            )

    return {
        "responsibilities": responsibilities[:MAX_ITEMS],
        "requirements": [_strip(x)[:300] for x in buckets["required"]][:MAX_ITEMS],
        "preferred": [_strip(x)[:300] for x in buckets["preferred"]][:MAX_ITEMS],
        "required_skills": required_skills,
        "preferred_skills": preferred_skills,
        "mentioned_skills": mentioned,
        "years_required": min(years) if years else None,
        "seniority_hint": seniority_hint(role_title, text[:500]),
        "company_facts": company_facts[:20],
    }
