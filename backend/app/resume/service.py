"""Resume use cases: upload (with reuse), review, corrections, re-extraction, delete."""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.resume.files import ResumeFileError, extract_resume
from app.resume.models import (
    CorrectionRequest,
    FieldCorrection,
    ResumeDetail,
    ResumeFieldView,
    ResumeSummary,
)
from app.resume.parser import (
    MACHINE_PROVENANCE,
    SECTIONS,
    USER_ENTERED,
    USER_REMOVED,
    USER_VERIFIED,
    parse_resume,
)
from app.resume.repository import ResumeRepository
from app.skills import normalize_skill, skill_key

MIN_TEXT_CHARS = 40

# Allowed value keys per section: (string keys, list-of-string keys, numeric keys)
_VALUE_SHAPES: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "skills": (("name",), (), ()),
    "experience": (("heading", "title", "company", "start", "end"), ("highlights",), ()),
    "education": (("text", "year"), (), ()),
    "projects": (("name",), ("highlights",), ()),
    "certifications": (("text",), (), ()),
}


class ResumeError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _clean_value(section: str, key: str, value: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ResumeError("invalid_value", "A value object is required for 'set'.")
    if section == "summary":
        if key == "years_experience":
            years = value.get("years")
            if not isinstance(years, int | float) or not 0 <= years <= 60:
                raise ResumeError("invalid_value", "years must be a number between 0 and 60.")
            return {"years": float(years)}
        text = str(value.get("text", "")).strip()
        if not text:
            raise ResumeError("invalid_value", "Summary text is required.")
        return {"text": text[:800]}
    strings, lists, _ = _VALUE_SHAPES[section]
    cleaned: dict[str, Any] = {}
    for name in strings:
        raw = value.get(name)
        if raw is not None:
            cleaned[name] = str(raw).strip()[:300]
    for name in lists:
        raw = value.get(name) or []
        if not isinstance(raw, list):
            raise ResumeError("invalid_value", f"{name} must be a list of strings.")
        cleaned[name] = [str(item).strip()[:300] for item in raw if str(item).strip()][:10]
    if not any(v for v in cleaned.values()):
        raise ResumeError("invalid_value", "The value is empty.")
    if section == "skills":
        cleaned["name"] = normalize_skill(cleaned.get("name", ""))[:80]
        cleaned["source"] = "user"
    return cleaned


class ResumeService:
    def __init__(self, repo: ResumeRepository, router_factory: Any = None) -> None:
        self.repo = repo
        self.router_factory = router_factory

    def _router(self, use_ai: bool) -> Any:
        if not use_ai or self.router_factory is None:
            return None
        return self.router_factory()

    def upload(
        self,
        owner_id: str,
        filename: str,
        content_type: str | None,
        data: bytes,
        *,
        use_ai: bool,
        cfg: Any,
    ) -> ResumeDetail:
        try:
            extracted = extract_resume(
                filename,
                content_type,
                data,
                max_bytes=cfg.resume_max_upload_mb * 1024 * 1024,
                max_pages=cfg.resume_max_pages,
                max_chars=cfg.resume_max_text_chars,
            )
        except ResumeFileError as exc:
            raise ResumeError(exc.code, exc.message, exc.status_code) from exc
        if len(extracted.text.strip()) < MIN_TEXT_CHARS:
            raise ResumeError(
                "no_text_extracted",
                "No readable text was found. Scanned or image-only resumes are not supported; "
                "upload a text-based PDF, DOCX or TXT.",
                422,
            )
        existing_id = self.repo.find_by_sha256(owner_id, extracted.sha256)
        if existing_id:
            detail = self.detail(owner_id, existing_id)
            detail.reused = True
            return detail

        fields, method, warnings = parse_resume(
            extracted.text, use_ai=use_ai, router=self._router(use_ai), owner_id=owner_id
        )
        resume_id = self.repo.create(
            owner_id=owner_id,
            filename=filename or f"resume.{extracted.file_type}",
            file_type=extracted.file_type,
            size_bytes=extracted.size_bytes,
            sha256=extracted.sha256,
            page_count=extracted.page_count,
            status="parsed",
            error_code=None,
            text=extracted.text,
            truncated=extracted.truncated,
            parse_method=method,
            warnings=[*extracted.warnings, *warnings],
            fields=fields,
        )
        return self.detail(owner_id, resume_id)

    def _require(self, owner_id: str, resume_id: str) -> dict[str, Any]:
        row = self.repo.get(owner_id, resume_id)
        if row is None:
            raise ResumeError("resume_not_found", "Resume not found.", 404)
        return row

    def detail(self, owner_id: str, resume_id: str, include_text: bool = False) -> ResumeDetail:
        row = self._require(owner_id, resume_id)
        sections: dict[str, list[ResumeFieldView]] = {s: [] for s in SECTIONS}
        removed = 0
        years: float | None = None
        for f in self.repo.fields(owner_id, resume_id):
            if f["provenance"] == USER_REMOVED:
                removed += 1
                continue
            if f["section"] == "summary" and f["field_key"] == "years_experience":
                years = f["value"].get("years")
            sections.setdefault(f["section"], []).append(
                ResumeFieldView(
                    section=f["section"],
                    key=f["field_key"],
                    value=f["value"],
                    provenance=f["provenance"],
                    confidence=f["confidence"],
                )
            )
        text = row.get("extracted_text") or ""
        return ResumeDetail(
            **summary(row).model_dump(),
            text_chars=len(text),
            text_truncated=bool(row.get("text_truncated")),
            warnings=json.loads(row.get("warnings_json") or "[]"),
            sections=sections,
            skills=[f.value.get("name", "") for f in sections["skills"]],
            years_experience=years,
            removed_count=removed,
            extracted_text=text if include_text else None,
        )

    def correct(self, owner_id: str, resume_id: str, request: CorrectionRequest) -> ResumeDetail:
        self._require(owner_id, resume_id)
        existing = {
            (f["section"], f["field_key"]): f for f in self.repo.fields(owner_id, resume_id)
        }
        with self.repo.db.connection() as conn:
            for c in request.corrections:
                self._apply(conn, owner_id, resume_id, c, existing)
            self.repo.touch(conn, owner_id, resume_id)
        return self.detail(owner_id, resume_id)

    def _apply(
        self,
        conn: Any,
        owner_id: str,
        resume_id: str,
        c: FieldCorrection,
        existing: dict[tuple[str, str], dict[str, Any]],
    ) -> None:
        if c.action == "set":
            key = c.key
            if c.section == "skills":
                name = (c.value or {}).get("name", "")
                key = skill_key(str(name)) or key
            elif c.section == "summary":
                key = key if key in {"summary", "years_experience"} else "summary"
            if not key:
                key = f"user-{uuid.uuid4().hex[:8]}"
            value = _clean_value(c.section, key, c.value)
            self.repo.upsert_user_field(
                conn, owner_id, resume_id, c.section, key, value, USER_ENTERED
            )
            return
        if not c.key or (c.section, c.key) not in existing:
            raise ResumeError("field_not_found", f"No {c.section} field '{c.key}'.", 404)
        current = existing[(c.section, c.key)]["provenance"]
        if c.action == "verify":
            if current in MACHINE_PROVENANCE:
                self.repo.set_provenance(conn, owner_id, resume_id, c.section, c.key, USER_VERIFIED)
            return
        self.repo.set_provenance(conn, owner_id, resume_id, c.section, c.key, USER_REMOVED)

    def reparse(self, owner_id: str, resume_id: str, use_ai: bool) -> ResumeDetail:
        row = self._require(owner_id, resume_id)
        text = row.get("extracted_text") or ""
        fields, method, warnings = parse_resume(
            text, use_ai=use_ai, router=self._router(use_ai), owner_id=owner_id
        )
        if row.get("text_truncated"):
            warnings = ["text_truncated", *warnings]
        skipped = self.repo.replace_machine_fields(owner_id, resume_id, fields, method, warnings)
        detail = self.detail(owner_id, resume_id)
        detail.skipped_user_fields = skipped
        return detail

    def delete(self, owner_id: str, resume_id: str) -> None:
        if not self.repo.delete(owner_id, resume_id):
            raise ResumeError("resume_not_found", "Resume not found.", 404)


def summary(row: dict[str, Any]) -> ResumeSummary:
    return ResumeSummary(
        resume_id=row["resume_id"],
        filename=row["filename"],
        file_type=row["file_type"],
        size_bytes=int(row["size_bytes"]),
        page_count=row.get("page_count"),
        status=row["status"],
        parse_method=row["parse_method"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
