"""Interview state machine and use cases.

States: ``draft -> active -> completed | abandoned`` (``draft -> abandoned`` too). Every
transition is a compare-and-swap on ``interviews.version``; callers may also pass
``expected_version`` to detect that their view is stale. Answer submission is idempotent on
the caller's ``Idempotency-Key``: replaying the same key and payload returns the original
result, reusing a key for a different payload is a conflict.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.interview.jobs import JOB_EVALUATE_ANSWER
from app.interview.models import (
    AnswerView,
    CreateInterviewRequest,
    EvaluationView,
    InterviewDetail,
    InterviewSummary,
    TurnView,
)
from app.interview.questions import plan_item, plan_questions
from app.interview.repository import (
    InterviewRepository,
    InterviewRow,
    JobRepository,
    VersionConflictError,
    is_unique_violation,
    new_id,
    utcnow,
)

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"active", "abandoned"},
    "active": {"completed", "abandoned"},
    "completed": set(),
    "abandoned": set(),
}
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")


class InterviewError(Exception):
    """Domain error with an HTTP-friendly status and machine-readable code."""

    status_code = 400

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class NotFoundError(InterviewError):
    status_code = 404


class ConflictError(InterviewError):
    status_code = 409


class InterviewService:
    def __init__(self, repo: InterviewRepository) -> None:
        self.repo = repo

    # ------------------------------------------------------------------ helpers
    def _load(self, owner_id: str, interview_id: str) -> InterviewRow:
        interview = self.repo.get_interview(owner_id, interview_id)
        if interview is None:
            raise NotFoundError("interview_not_found", "Interview not found.")
        return interview

    @staticmethod
    def _check_version(interview: InterviewRow, expected: int | None) -> None:
        if expected is not None and expected != interview.version:
            raise ConflictError(
                "version_conflict",
                f"Interview changed (version {interview.version}, expected {expected}). "
                "Reload and try again.",
            )

    @staticmethod
    def _check_transition(interview: InterviewRow, target: str) -> None:
        if target not in ALLOWED_TRANSITIONS.get(interview.status, set()):
            raise ConflictError(
                "invalid_transition",
                f"Cannot move interview from '{interview.status}' to '{target}'.",
            )

    @staticmethod
    def _cas(conn, interview: InterviewRow, **fields: Any) -> int:
        try:
            return InterviewRepository.cas_update(conn, interview, **fields)
        except VersionConflictError as exc:
            raise ConflictError(
                "version_conflict", "Interview was changed concurrently. Reload and try again."
            ) from exc

    # ------------------------------------------------------------------ use cases
    def create(self, owner_id: str, request: CreateInterviewRequest) -> InterviewDetail:
        role_title = (request.role_title or "").strip()
        difficulty = request.difficulty
        if request.job_context_id:
            from app.jobctx.repository import JobContextRepository

            context = JobContextRepository(self.repo.db).get(owner_id, request.job_context_id)
            if context is None:
                raise NotFoundError("job_context_not_found", "Job context not found.")
            role_title = role_title or context["role_title"]
            if difficulty is None:
                hint = json.loads(context.get("parsed_json") or "{}").get("seniority_hint")
                difficulty = context.get("seniority") or hint
        if request.resume_id:
            from app.resume.repository import ResumeRepository

            if ResumeRepository(self.repo.db).get(owner_id, request.resume_id) is None:
                raise NotFoundError("resume_not_found", "Resume not found.")
        if len(role_title) < 2:
            raise InterviewError(
                "role_required", "A target role is required (role_title or job_context_id)."
            )
        seed = new_id("seed")
        plan = self._plan(owner_id, request, difficulty, seed)
        if not plan:
            raise InterviewError("no_questions", "No approved questions match this setup.")
        interview = self.repo.create_interview(
            owner_id=owner_id,
            role_title=role_title,
            interview_type=request.interview_type,
            difficulty=difficulty,
            mode=request.mode,
            plan=plan,
            job_context_id=request.job_context_id,
            resume_id=request.resume_id,
        )
        return self.detail(owner_id, interview.interview_id)

    def _plan(
        self, owner_id: str, request: CreateInterviewRequest, difficulty: str | None, seed: str
    ) -> list[dict[str, Any]]:
        from app.questions.metadata import INTERVIEW_TYPE_MAP
        from app.questions.repository import QuestionRepository

        questions = QuestionRepository(self.repo.db)
        if request.question_ids:
            chosen = []
            for question_id in dict.fromkeys(request.question_ids):
                row = questions.get(owner_id, question_id)
                if row is None or row["lifecycle"] == "retired":
                    raise NotFoundError("question_not_found", f"Question {question_id} not found.")
                chosen.append(plan_item(row))
            return chosen
        types = INTERVIEW_TYPE_MAP.get(request.interview_type, INTERVIEW_TYPE_MAP["mixed"])
        preferred = (
            questions.list(
                owner_id,
                question_types=types,
                job_context_id=request.job_context_id,
                include_shared=False,
            )
            if request.job_context_id
            else []
        )
        bank = questions.list(owner_id, question_types=types, provenance="approved_bank")
        return plan_questions(
            request.interview_type,
            difficulty,
            request.question_count,
            seed,
            bank=bank,
            preferred=preferred,
        )

    def start(self, owner_id: str, interview_id: str, expected: int | None) -> InterviewDetail:
        interview = self._load(owner_id, interview_id)
        self._check_version(interview, expected)
        self._check_transition(interview, "active")
        with self.repo.db.connection() as conn:
            self._cas(conn, interview, status="active", current_turn_index=0, started_at=utcnow())
            InterviewRepository.insert_turn(conn, interview, 0, interview.plan[0])
        return self.detail(owner_id, interview_id)

    def submit_answer(
        self,
        owner_id: str,
        interview_id: str,
        turn_id: str,
        answer_text: str,
        idempotency_key: str | None,
        expected: int | None,
    ) -> tuple[bool, str | None, InterviewDetail]:
        """Returns (replayed, job_id_to_kick, detail)."""
        if not idempotency_key or not IDEMPOTENCY_KEY_RE.match(idempotency_key):
            raise InterviewError(
                "idempotency_key_required",
                "Send an Idempotency-Key header (8-128 chars: letters, digits, . _ : -).",
            )
        text = answer_text.strip()
        if not text:
            raise InterviewError("empty_answer", "Answer text is empty.")

        replay = self._replay(owner_id, interview_id, turn_id, text, idempotency_key)
        if replay is not None:
            return True, None, replay

        interview = self._load(owner_id, interview_id)
        self._check_version(interview, expected)
        if interview.status != "active":
            raise ConflictError("interview_not_active", "Interview is not active.")
        turn = self.repo.get_turn(owner_id, interview_id, turn_id)
        if turn is None:
            raise NotFoundError("turn_not_found", "Question not found in this interview.")
        if turn["turn_index"] != interview.current_turn_index or turn["status"] != "asked":
            raise ConflictError("turn_not_open", "This question is no longer open for answers.")

        answer = {
            "answer_id": new_id("ans"),
            "interview_id": interview_id,
            "turn_id": turn_id,
            "owner_id": owner_id,
        }
        now = utcnow()
        try:
            with self.repo.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO answers (
                        answer_id, interview_id, turn_id, owner_id, idempotency_key,
                        input_mode, answer_text, word_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'text', ?, ?, ?)
                    """,
                    (
                        answer["answer_id"],
                        interview_id,
                        turn_id,
                        owner_id,
                        idempotency_key,
                        text,
                        len(text.split()),
                        now,
                    ),
                )
                cur = conn.execute(
                    "UPDATE interview_turns SET status = 'answered', answered_at = ? "
                    "WHERE turn_id = ? AND status = 'asked'",
                    (now, turn_id),
                )
                if cur.rowcount != 1:
                    raise ConflictError("turn_not_open", "This question was already answered.")
                evaluation_id = InterviewRepository.insert_evaluation(
                    conn, answer=answer, version=1
                )
                job_id = JobRepository.enqueue(
                    conn,
                    job_type=JOB_EVALUATE_ANSWER,
                    owner_id=owner_id,
                    payload={"evaluation_id": evaluation_id, "interview_id": interview_id},
                )
                self._cas(conn, interview)
        except Exception as exc:
            if is_unique_violation(exc):
                replay = self._replay(owner_id, interview_id, turn_id, text, idempotency_key)
                if replay is not None:
                    return True, None, replay
                raise ConflictError("turn_not_open", "This question was already answered.") from exc
            raise
        return False, job_id, self.detail(owner_id, interview_id)

    def _replay(
        self, owner_id: str, interview_id: str, turn_id: str, text: str, key: str
    ) -> InterviewDetail | None:
        existing = self.repo.get_answer_by_key(owner_id, key)
        if existing is None:
            return None
        if (
            existing["interview_id"] != interview_id
            or existing["turn_id"] != turn_id
            or existing["answer_text"] != text
        ):
            raise ConflictError(
                "idempotency_key_reused",
                "This Idempotency-Key was already used for a different answer.",
            )
        return self.detail(owner_id, interview_id)

    def skip(
        self, owner_id: str, interview_id: str, turn_id: str, expected: int | None
    ) -> InterviewDetail:
        interview = self._load(owner_id, interview_id)
        self._check_version(interview, expected)
        if interview.status != "active":
            raise ConflictError("interview_not_active", "Interview is not active.")
        turn = self.repo.get_turn(owner_id, interview_id, turn_id)
        if turn is None:
            raise NotFoundError("turn_not_found", "Question not found in this interview.")
        if turn["turn_index"] != interview.current_turn_index or turn["status"] != "asked":
            raise ConflictError("turn_not_open", "This question is no longer open.")
        with self.repo.db.connection() as conn:
            cur = conn.execute(
                "UPDATE interview_turns SET status = 'skipped' WHERE turn_id = ? "
                "AND status = 'asked'",
                (turn_id,),
            )
            if cur.rowcount != 1:
                raise ConflictError("turn_not_open", "This question is no longer open.")
            self._cas(conn, interview)
        return self.detail(owner_id, interview_id)

    def advance(self, owner_id: str, interview_id: str, expected: int | None) -> InterviewDetail:
        """Move to the next planned question, or complete the interview after the last one."""
        interview = self._load(owner_id, interview_id)
        self._check_version(interview, expected)
        if interview.status != "active":
            raise ConflictError("interview_not_active", "Interview is not active.")
        turns = self.repo.list_turns(owner_id, interview_id)
        current = next((t for t in turns if t["turn_index"] == interview.current_turn_index), None)
        if current is not None and current["status"] == "asked":
            raise ConflictError(
                "current_turn_open", "Answer or skip the current question before moving on."
            )
        next_index = interview.current_turn_index + 1
        with self.repo.db.connection() as conn:
            if next_index < len(interview.plan):
                self._cas(conn, interview, current_turn_index=next_index)
                InterviewRepository.insert_turn(
                    conn, interview, next_index, interview.plan[next_index]
                )
            else:
                self._cas(conn, interview, status="completed", ended_at=utcnow())
        return self.detail(owner_id, interview_id)

    def end(
        self, owner_id: str, interview_id: str, target: str, expected: int | None
    ) -> InterviewDetail:
        """Finish early (``completed``) or abandon. An open question is marked skipped."""
        interview = self._load(owner_id, interview_id)
        self._check_version(interview, expected)
        self._check_transition(interview, target)
        with self.repo.db.connection() as conn:
            conn.execute(
                "UPDATE interview_turns SET status = 'skipped' "
                "WHERE interview_id = ? AND status = 'asked'",
                (interview_id,),
            )
            self._cas(conn, interview, status=target, ended_at=utcnow())
        return self.detail(owner_id, interview_id)

    def retry_evaluation(self, owner_id: str, answer_id: str) -> tuple[str | None, EvaluationView]:
        """Re-queue a failed evaluation as a new version. Idempotent while one is in flight."""
        answer = self.repo.get_answer(owner_id, answer_id)
        if answer is None:
            raise NotFoundError("answer_not_found", "Answer not found.")
        latest = self.repo.latest_evaluation_for_answer(owner_id, answer_id)
        if latest is not None and latest["status"] in {"pending", "running", "completed"}:
            if latest["status"] == "completed":
                raise ConflictError(
                    "evaluation_completed", "This answer already has a completed evaluation."
                )
            return None, _evaluation_view(latest)
        version = (latest["version"] if latest else 0) + 1
        try:
            with self.repo.db.connection() as conn:
                evaluation_id = InterviewRepository.insert_evaluation(
                    conn, answer=answer, version=version
                )
                job_id = JobRepository.enqueue(
                    conn,
                    job_type=JOB_EVALUATE_ANSWER,
                    owner_id=owner_id,
                    payload={
                        "evaluation_id": evaluation_id,
                        "interview_id": answer["interview_id"],
                    },
                )
        except Exception as exc:
            if is_unique_violation(exc):  # concurrent retry created this version first
                again = self.repo.latest_evaluation_for_answer(owner_id, answer_id)
                assert again is not None
                return None, _evaluation_view(again)
            raise
        created = self.repo.latest_evaluation_for_answer(owner_id, answer_id)
        assert created is not None
        return job_id, _evaluation_view(created)

    # ------------------------------------------------------------------ read models
    def detail(self, owner_id: str, interview_id: str) -> InterviewDetail:
        interview = self._load(owner_id, interview_id)
        answers = self.repo.answers_for_interview(owner_id, interview_id)
        evaluations = self.repo.latest_evaluations(owner_id, interview_id)
        turns: list[TurnView] = []
        for t in self.repo.list_turns(owner_id, interview_id):
            answer = answers.get(t["turn_id"])
            evaluation = evaluations.get(answer["answer_id"]) if answer else None
            turns.append(
                TurnView(
                    turn_id=t["turn_id"],
                    turn_index=t["turn_index"],
                    status=t["status"],
                    question_id=t["question_id"],
                    question_text=t["question_text"],
                    question_category=t["question_category"],
                    difficulty=t["difficulty"],
                    provenance=t["provenance"],
                    asked_at=t["asked_at"],
                    answered_at=t["answered_at"],
                    answer=AnswerView(
                        answer_id=answer["answer_id"],
                        input_mode=answer["input_mode"],
                        answer_text=answer["answer_text"],
                        word_count=answer["word_count"],
                        created_at=answer["created_at"],
                    )
                    if answer
                    else None,
                    evaluation=_evaluation_view(evaluation) if evaluation else None,
                )
            )
        current = next(
            (
                t
                for t in turns
                if t.turn_index == interview.current_turn_index and interview.status == "active"
            ),
            None,
        )
        return InterviewDetail(
            **summary(interview).model_dump(),
            turns=turns,
            current_turn=current,
            answered_count=sum(1 for t in turns if t.status == "answered"),
            pending_evaluations=sum(
                1 for t in turns if t.evaluation and t.evaluation.status in {"pending", "running"}
            ),
        )


def summary(interview: InterviewRow) -> InterviewSummary:
    return InterviewSummary(
        interview_id=interview.interview_id,
        status=interview.status,  # type: ignore[arg-type]
        mode=interview.mode,
        role_title=interview.role_title,
        interview_type=interview.interview_type,
        difficulty=interview.difficulty,
        planned_question_count=interview.planned_question_count,
        current_turn_index=interview.current_turn_index,
        version=interview.version,
        created_at=interview.created_at,
        updated_at=interview.updated_at,
        started_at=interview.started_at,
        ended_at=interview.ended_at,
        job_context_id=interview.job_context_id,
        resume_id=interview.resume_id,
    )


def _evaluation_view(row: dict[str, Any]) -> EvaluationView:
    return EvaluationView(
        evaluation_id=row["evaluation_id"],
        answer_id=row["answer_id"],
        version=int(row["version"]),
        status=row["status"],
        evaluator=row.get("evaluator"),
        rubric_version=row.get("rubric_version"),
        provider=row.get("provider"),
        model=row.get("model"),
        result=json.loads(row["result_json"]) if row.get("result_json") else None,
        error_code=row.get("error_code"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
