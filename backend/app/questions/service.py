"""Use cases for the v2 question bank: list, author, generate (grounded) and curate."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from app.interview.questions import plan_questions
from app.interview.repository import new_id
from app.questions.generator import (
    DraftQuestionSet,
    GenerationContext,
    apply_guards,
    build_prompt,
)
from app.questions.metadata import (
    DEFAULT_DURATION_SECONDS,
    GENERATED,
    INTERVIEW_TYPE_MAP,
    USER_ENTERED,
)
from app.questions.models import (
    GenerateQuestionsRequest,
    GenerateQuestionsResponse,
    QuestionCreate,
    QuestionView,
    RejectedDraft,
)
from app.questions.repository import QuestionRepository
from app.skills import normalize_skill

logger = logging.getLogger(__name__)


class QuestionError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def view(row: dict[str, Any]) -> QuestionView:
    return QuestionView(**{**row, "shared": row.get("owner_id") is None})


class QuestionService:
    def __init__(self, repo: QuestionRepository, router_factory: Callable[[], Any]) -> None:
        self.repo = repo
        self.router_factory = router_factory

    # ------------------------------------------------------------------ authoring
    def create(self, owner_id: str, payload: QuestionCreate) -> QuestionView:
        if payload.job_context_id:
            self._job_context(owner_id, payload.job_context_id)
        question_id = self.repo.create(
            owner_id,
            {
                "text": " ".join(payload.text.split()),
                "question_type": payload.question_type,
                "difficulty": payload.difficulty,
                "skills": [normalize_skill(s)[:60] for s in payload.skills if s.strip()],
                "expected_concepts": [c.strip()[:160] for c in payload.expected_concepts],
                "context_hint": payload.context_hint.strip(),
                "target_duration_seconds": DEFAULT_DURATION_SECONDS[payload.question_type],
                "provenance": USER_ENTERED,
                "lifecycle": "approved",
                "source_job_context_id": payload.job_context_id,
            },
        )
        return view(self.repo.get(owner_id, question_id))

    def set_lifecycle(self, owner_id: str, question_id: str, lifecycle: str) -> QuestionView:
        row = self.repo.get(owner_id, question_id)
        if row is None:
            raise QuestionError("question_not_found", "Question not found.", 404)
        if row["owner_id"] is None:
            raise QuestionError(
                "shared_question_read_only", "Questions in the shared bank cannot be changed.", 403
            )
        self.repo.set_lifecycle(owner_id, question_id, lifecycle)
        return view(self.repo.get(owner_id, question_id))

    # ------------------------------------------------------------------ generation
    def _job_context(self, owner_id: str, job_context_id: str) -> dict[str, Any]:
        from app.jobctx.repository import JobContextRepository

        row = JobContextRepository(self.repo.db).get(owner_id, job_context_id)
        if row is None:
            raise QuestionError("job_context_not_found", "Job context not found.", 404)
        return row

    def _context(self, owner_id: str, req: GenerateQuestionsRequest) -> GenerationContext:
        from app.profile.repository import ProfileRepository
        from app.resume.parser import USER_REMOVED
        from app.resume.repository import ResumeRepository

        ctx = GenerationContext(role_title=(req.role_title or "").strip())
        if req.job_context_id:
            job = self._job_context(owner_id, req.job_context_id)
            ctx.role_title = ctx.role_title or job["role_title"]
            ctx.company_name = job.get("company_name")
            ctx.seniority = job.get("seniority")
            ctx.jd_text = job.get("jd_text") or ""
            ctx.company_notes = job.get("company_notes") or ""
            ctx.jd_parsed = json.loads(job.get("parsed_json") or "{}")
        if len(ctx.role_title) < 2:
            raise QuestionError(
                "role_required", "A target role is required (role_title or job_context_id)."
            )
        if req.resume_id:
            resumes = ResumeRepository(self.repo.db)
            resume = resumes.get(owner_id, req.resume_id)
            if resume is None:
                raise QuestionError("resume_not_found", "Resume not found.", 404)
            ctx.resume_text = resume.get("extracted_text") or ""
            for f in resumes.fields(owner_id, req.resume_id):
                if f["provenance"] == USER_REMOVED:
                    continue
                value = f["value"]
                if f["section"] == "skills" and value.get("name"):
                    ctx.resume_skills.append(value["name"])
                elif f["section"] == "experience":
                    parts = [value.get("heading") or value.get("title") or ""]
                    parts += (value.get("highlights") or [])[:3]
                    ctx.resume_entries.append(" | ".join(p for p in parts if p))
                elif f["section"] == "projects" and value.get("name"):
                    ctx.resume_entries.append(value["name"])
        ctx.profile_skills = ProfileRepository(self.repo.db).get_or_create(owner_id)["skills"]
        return ctx

    def _fallback(
        self, owner_id: str, req: GenerateQuestionsRequest, difficulty: str | None
    ) -> list[QuestionView]:
        types = INTERVIEW_TYPE_MAP[req.interview_type]
        bank = self.repo.list(owner_id, question_types=types, provenance="approved_bank")
        by_id = {q["question_id"]: q for q in bank}
        plan = plan_questions(req.interview_type, difficulty, req.count, new_id("seed"), bank=bank)
        return [view(by_id[item["question_id"]]) for item in plan]

    def generate(self, owner_id: str, req: GenerateQuestionsRequest) -> GenerateQuestionsResponse:
        ctx = self._context(owner_id, req)
        difficulty = req.difficulty or ctx.seniority or ctx.jd_parsed.get("seniority_hint")
        types = INTERVIEW_TYPE_MAP[req.interview_type]

        router = self.router_factory()
        if router is None or not router.is_configured():
            return GenerateQuestionsResponse(
                method="fallback",
                questions=self._fallback(owner_id, req, difficulty),
                warnings=["ai_generation_not_configured"],
            )
        from app.llm.base import LLMError, LLMRequest

        system, user = build_prompt(ctx, types, difficulty, min(req.count + 2, 12))
        request = LLMRequest(
            system=system,
            user=user,
            purpose="question_generation",
            json_output=True,
            max_output_tokens=2048,
            owner_id=owner_id,
        )
        try:
            data, response = router.generate_structured(request, DraftQuestionSet)
        except LLMError as exc:
            logger.info("Question generation unavailable (%s)", type(exc).__name__)
            return GenerateQuestionsResponse(
                method="fallback",
                questions=self._fallback(owner_id, req, difficulty),
                warnings=["ai_generation_failed"],
            )

        guarded = apply_guards(
            data.questions,
            ctx,
            types,
            difficulty,
            self.repo.texts_for_dedup(owner_id),
            req.count,
        )
        warnings: list[str] = []
        if guarded.skills_dropped:
            warnings.append(f"ungrounded_skills_dropped:{guarded.skills_dropped}")
        rejected = [RejectedDraft(**r) for r in guarded.rejected]
        if not guarded.accepted:
            return GenerateQuestionsResponse(
                method="fallback",
                questions=self._fallback(owner_id, req, difficulty),
                rejected=rejected,
                warnings=[*warnings, "no_grounded_questions"],
            )
        if len(guarded.accepted) < req.count:
            warnings.append(f"fewer_than_requested:{len(guarded.accepted)}")
        model = f"{response.provider}/{response.model}" if response is not None else None
        saved = []
        for values in guarded.accepted:
            question_id = self.repo.create(
                owner_id,
                {
                    **values,
                    "target_duration_seconds": DEFAULT_DURATION_SECONDS[values["question_type"]],
                    "provenance": GENERATED,
                    "lifecycle": "draft",
                    "source_job_context_id": req.job_context_id,
                    "source_resume_id": req.resume_id,
                    "generation_model": model,
                    "role_tags": [ctx.role_title[:80]],
                },
            )
            saved.append(view(self.repo.get(owner_id, question_id)))
        return GenerateQuestionsResponse(
            method="ai", questions=saved, rejected=rejected, warnings=warnings
        )
