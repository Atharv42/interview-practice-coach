"""Evaluation job runner and the in-process background worker.

Design (plan decision G3): jobs live in the ``jobs`` table, so they survive restarts. One
in-process worker polls for due jobs; answer submission also "kicks" the new job right away.
Claiming is a compare-and-swap (``pending`` -> ``running``), so a job never runs twice even if
the kick and the poller race. Failed attempts are retried with exponential backoff; after the
last attempt the evaluation is marked ``failed`` and no result is ever fabricated.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

from starlette.concurrency import run_in_threadpool

from app.evaluation.evaluator import RubricEvaluator
from app.evaluation.scoring import EvaluationContext
from app.interview.evaluator import EvaluationOutcome
from app.interview.repository import InterviewRepository, JobRepository
from app.llm.router import get_llm_router
from app.questions.repository import QuestionRepository
from app.storage.database import Database, get_database

logger = logging.getLogger(__name__)

JOB_EVALUATE_ANSWER = "evaluate_answer"
RETRY_BASE_SECONDS = 5.0

Evaluator = Callable[[EvaluationContext], EvaluationOutcome]


class EvaluationJobRunner:
    """Runs ``evaluate_answer`` jobs."""

    def __init__(self, db: Database | None = None, evaluator: Evaluator | None = None) -> None:
        self.db = db or get_database()
        self.jobs = JobRepository(self.db)
        self.interviews = InterviewRepository(self.db)
        self.questions = QuestionRepository(self.db)
        self.evaluator = evaluator or RubricEvaluator(get_llm_router).evaluate

    def _context(self, owner_id: str, turn: dict, answer: dict) -> EvaluationContext:
        interview = self.interviews.get_interview(owner_id, answer["interview_id"])
        question = (
            self.questions.get(owner_id, turn["question_id"]) if turn.get("question_id") else None
        ) or {}
        return EvaluationContext(
            question_text=turn["question_text"],
            answer_text=answer["answer_text"],
            question_type=turn.get("question_category") or question.get("question_type"),
            difficulty=turn.get("difficulty") or (interview.difficulty if interview else None),
            role_title=interview.role_title if interview else None,
            expected_concepts=tuple(question.get("expected_concepts") or ()),
            guidance=question.get("context_hint"),
            owner_id=owner_id,
            rubric_ref=question.get("rubric_ref"),
        )

    def run_job(self, job_id: str) -> bool:
        """Claim and run one job. Returns True if this call ran it (success or failure)."""
        job = self.jobs.claim(job_id)
        if job is None:
            return False
        if job["job_type"] != JOB_EVALUATE_ANSWER:
            self.jobs.mark_failed({**job, "max_attempts": 0}, "unknown_job_type", 0)
            return True

        evaluation_id = job["payload"].get("evaluation_id", "")
        evaluation = self.interviews.get_evaluation(evaluation_id)
        if evaluation is None or evaluation["status"] in {"completed", "failed"}:
            self.jobs.mark_succeeded(job_id)  # nothing left to do (deleted or already final)
            return True

        owner_id = evaluation["owner_id"]
        answer = self.interviews.get_answer(owner_id, evaluation["answer_id"])
        turn = (
            self.interviews.get_turn(owner_id, answer["interview_id"], answer["turn_id"])
            if answer
            else None
        )
        if answer is None or turn is None:
            self.interviews.set_evaluation_status(evaluation_id, "failed", error_code="missing")
            self.jobs.mark_failed({**job, "max_attempts": 0}, "missing_answer", 0)
            return True

        self.interviews.set_evaluation_status(evaluation_id, "running")
        try:
            outcome = self.evaluator(self._context(owner_id, turn, answer))
        except Exception as exc:
            error_code = type(exc).__name__
            delay = RETRY_BASE_SECONDS * (2 ** max(0, int(job["attempts"]) - 1))
            will_retry = self.jobs.mark_failed(job, error_code, delay)
            self.interviews.set_evaluation_status(
                evaluation_id,
                "pending" if will_retry else "failed",
                error_code=error_code,
            )
            logger.warning(
                "Evaluation job %s failed (%s); retry=%s", job_id, error_code, will_retry
            )
            return True

        self.interviews.set_evaluation_status(
            evaluation_id,
            "completed",
            evaluator=outcome.evaluator,
            rubric_version=outcome.rubric_version,
            provider=outcome.provider,
            model=outcome.model,
            result_json=json.dumps(outcome.result, separators=(",", ":")),
            error_code=None,
        )
        self.jobs.mark_succeeded(job_id)
        return True

    def run_due(self, limit: int = 10) -> int:
        """Run up to ``limit`` due jobs. Returns how many this call ran."""
        ran = 0
        for job_id in self.jobs.due_job_ids(limit):
            if self.run_job(job_id):
                ran += 1
        return ran


async def job_worker_loop(poll_seconds: float, stop: asyncio.Event) -> None:
    """Poll for due jobs until ``stop`` is set. Errors are logged, never fatal."""
    try:
        requeued = await run_in_threadpool(JobRepository().requeue_stale_running)
        if requeued:
            logger.info("Re-queued %d interrupted job(s) after restart", requeued)
    except Exception as exc:  # pragma: no cover - DB may be waking up
        logger.warning("Could not re-queue stale jobs (%s)", type(exc).__name__)

    while not stop.is_set():
        try:
            await run_in_threadpool(EvaluationJobRunner().run_due)
        except Exception as exc:  # pragma: no cover - keep the worker alive
            logger.warning("Job worker iteration failed (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
        except TimeoutError:
            pass
