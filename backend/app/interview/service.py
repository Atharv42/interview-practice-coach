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
from datetime import UTC, datetime
from typing import Any

from app.interview import orchestrator as orch
from app.interview.jobs import JOB_EVALUATE_ANSWER
from app.interview.models import (
    AnswerView,
    ClarificationView,
    CoverageItem,
    CreateInterviewRequest,
    DecisionView,
    EvaluationView,
    InterviewDetail,
    InterviewSummary,
    OrchestrationView,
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
RESERVE_FACTOR = 2  # extra bank questions kept per planned one, for difficulty adaptation
MAX_RESERVE = 20
ORCHESTRATOR_PROVENANCE = "orchestrator"


def _now() -> datetime:
    """Clock used for time budgets (patched in tests)."""
    return datetime.now(UTC)


def _seconds_since(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        started = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return max(0, int((_now() - started).total_seconds()))


def _plan_index(turn: dict[str, Any]) -> int:
    value = turn.get("plan_index")
    return int(turn["turn_index"] if value is None else value)


def _state(interview: InterviewRow) -> dict[str, Any]:
    """Orchestration state; interviews created before WP7 run in fixed order."""
    if interview.orchestration:
        return dict(interview.orchestration)
    return {
        "v": 0,
        "adaptive": False,
        "max_follow_ups_per_question": 0,
        "time_budget_seconds": None,
        "target_difficulty": interview.difficulty,
        "difficulty_bounds": None,
        "plan_cursor": max(interview.current_turn_index, 0),
        "follow_ups_used": 0,
        "reserve": [],
    }


def _dump(state: dict[str, Any]) -> str:
    return json.dumps(state, separators=(",", ":"))


def _adapt_item(
    plan: list[dict[str, Any]], index: int, reserve: list[dict[str, Any]], target: str | None
) -> dict[str, str] | None:
    """Swap the next planned bank question for a reserve one of the same type whose
    difficulty is closer to ``target``. Explicitly chosen and job-context questions stay."""
    order = orch.DIFFICULTY_ORDER
    if target not in order or index >= len(plan):
        return None
    item = plan[index]
    if item.get("provenance") != "approved_bank" or item.get("difficulty") == target:
        return None

    def distance(q: dict[str, Any]) -> int:
        d = q.get("difficulty")
        return abs(order.index(d) - order.index(target)) if d in order else len(order)

    candidates = [
        r
        for r in reserve
        if r.get("category") == item.get("category")
        and r.get("provenance") == "approved_bank"
        and distance(r) < distance(item)
    ]
    if not candidates:
        return None
    best = min(candidates, key=distance)
    plan[index] = best
    reserve.remove(best)
    reserve.append(item)
    return {"out": str(item.get("question_id")), "in": str(best.get("question_id"))}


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


class UnprocessableError(InterviewError):
    status_code = 422


class UnavailableError(InterviewError):
    status_code = 503


class TooLargeError(InterviewError):
    status_code = 413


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
        plan, reserve = self._plan(owner_id, request, difficulty, seed)
        if not plan:
            raise InterviewError("no_questions", "No approved questions match this setup.")
        if request.time_budget_minutes == 0:
            budget = None
        elif request.time_budget_minutes:
            budget = request.time_budget_minutes * 60
        else:
            budget = orch.default_time_budget(plan)
        adaptive = request.adaptive
        orchestration = {
            "v": 1,
            "adaptive": adaptive,
            "max_follow_ups_per_question": request.max_follow_ups_per_question if adaptive else 0,
            "time_budget_seconds": budget,
            "target_difficulty": difficulty,
            "difficulty_bounds": list(orch.difficulty_bounds(difficulty) or []) or None
            if adaptive
            else None,
            "plan_cursor": 0,
            "follow_ups_used": 0,
            "reserve": reserve if adaptive else [],
        }
        interview = self.repo.create_interview(
            owner_id=owner_id,
            role_title=role_title,
            interview_type=request.interview_type,
            difficulty=difficulty,
            mode=request.mode,
            plan=plan,
            job_context_id=request.job_context_id,
            resume_id=request.resume_id,
            orchestration=orchestration,
        )
        return self.detail(owner_id, interview.interview_id)

    def _plan(
        self, owner_id: str, request: CreateInterviewRequest, difficulty: str | None, seed: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return (plan, reserve). The reserve feeds difficulty adaptation; explicit
        question choices get no reserve and are never swapped."""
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
            return chosen, []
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
        count = request.question_count
        extra = min(MAX_RESERVE, count * RESERVE_FACTOR)
        # plan_questions is prefix-stable: the first ``count`` items are the same plan the
        # caller would get without a reserve.
        items = plan_questions(
            request.interview_type,
            difficulty,
            count + extra,
            seed,
            bank=bank,
            preferred=preferred,
        )
        return items[:count], items[count:]

    def start(self, owner_id: str, interview_id: str, expected: int | None) -> InterviewDetail:
        interview = self._load(owner_id, interview_id)
        self._check_version(interview, expected)
        self._check_transition(interview, "active")
        with self.repo.db.connection() as conn:
            self._cas(conn, interview, status="active", current_turn_index=0, started_at=utcnow())
            turn_id = InterviewRepository.insert_turn(
                conn, interview, 0, interview.plan[0], plan_index=0
            )
            InterviewRepository.insert_decision(
                conn,
                interview,
                actor="orchestrator",
                action="start",
                reason_code="interview_started",
                reason="Interview started with the first planned question.",
                to_turn_id=turn_id,
                signals={"plan_index": 0, "planned_questions": len(interview.plan)},
            )
        return self.detail(owner_id, interview_id)

    def submit_answer(
        self,
        owner_id: str,
        interview_id: str,
        turn_id: str,
        answer_text: str,
        idempotency_key: str | None,
        expected: int | None,
        voice_session_id: str | None = None,
    ) -> tuple[bool, str | None, InterviewDetail]:
        """Returns (replayed, job_id_to_kick, detail).

        With ``voice_session_id`` the answer is a voice answer: the recording was transcribed by
        ``transcribe_voice`` and ``answer_text`` is that transcript, possibly corrected by the
        candidate (recorded as ``transcript_edited``; the original stays with the recording).
        """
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

        input_mode = "text"
        transcript_edited = 0
        if voice_session_id:
            original = self.repo.voice_transcript(owner_id, voice_session_id, interview_id, turn_id)
            if original is None:
                raise NotFoundError(
                    "voice_recording_not_found", "That voice recording was not found."
                )
            if self.repo.session_in_use(voice_session_id):
                raise ConflictError(
                    "voice_recording_used", "That voice recording already answered a question."
                )
            input_mode = "voice"
            transcript_edited = int(" ".join(original.split()) != " ".join(text.split()))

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
                        input_mode, answer_text, word_count, session_id, transcript_edited,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        answer["answer_id"],
                        interview_id,
                        turn_id,
                        owner_id,
                        idempotency_key,
                        input_mode,
                        text,
                        len(text.split()),
                        voice_session_id if input_mode == "voice" else None,
                        transcript_edited,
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
        if input_mode == "voice":
            self.repo.delete_unused_voice_takes(owner_id, interview_id, turn_id)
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
        self.repo.delete_unused_voice_takes(owner_id, interview_id, turn_id)
        return self.detail(owner_id, interview_id)

    def advance(self, owner_id: str, interview_id: str, expected: int | None) -> InterviewDetail:
        """Let the orchestrator choose the next step: follow-up, clarification, the next
        planned question, or the end. The decision and its reason are logged."""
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
        state = _state(interview)
        cursor = int(state.get("plan_cursor", 0))
        decisions = self.repo.list_decisions(owner_id, interview_id)
        item_turns = [t for t in turns if _plan_index(t) == cursor]
        root = next((t for t in item_turns if t.get("turn_kind", "question") == "question"), None)
        root = root or current or (item_turns[0] if item_turns else None)

        if current is None or root is None:  # defensive: nothing asked yet under this item
            decision = orch.Decision("next_question", "planned_order", "Next planned question.")
        else:
            decision = orch.decide(
                self._decision_context(
                    owner_id, interview, state, current, root, item_turns, decisions
                )
            )
        decision.signals["plan_index"] = cursor
        if decision.probe_key:
            decision.signals["probe_key"] = decision.probe_key

        next_turn_index = interview.current_turn_index + 1
        with self.repo.db.connection() as conn:
            to_turn_id: str | None = None
            if decision.action in {"follow_up", "clarify"} and root is not None:
                text = decision.question_text or ""
                if decision.action == "clarify":
                    hint = self._question_row(owner_id, root).get("context_hint") or ""
                    hint = f" {hint.strip()}" if hint.strip() else ""
                    text = f"{text}{hint} The question again: {root['question_text']}"
                to_turn_id = InterviewRepository.insert_turn(
                    conn,
                    interview,
                    next_turn_index,
                    {
                        "question_id": None,
                        "question_text": text,
                        "category": root.get("question_category"),
                        "difficulty": root.get("difficulty"),
                        "provenance": ORCHESTRATOR_PROVENANCE,
                    },
                    turn_kind="follow_up" if decision.action == "follow_up" else "clarification",
                    parent_turn_id=root["turn_id"],
                    plan_index=cursor,
                )
                state["follow_ups_used"] = int(state.get("follow_ups_used", 0)) + 1
                self._cas(
                    conn,
                    interview,
                    current_turn_index=next_turn_index,
                    orchestration_json=_dump(state),
                )
            elif decision.action == "next_question":
                plan = [dict(item) for item in interview.plan]
                next_plan = cursor + 1
                target = decision.target_difficulty or state.get("target_difficulty")
                state["target_difficulty"] = target
                swapped = None
                if state.get("adaptive"):
                    swapped = _adapt_item(plan, next_plan, state.setdefault("reserve", []), target)
                if swapped:
                    decision.signals["question_swapped"] = swapped
                    decision.reason += (
                        f" Next question adjusted to {plan[next_plan].get('difficulty')} "
                        "difficulty."
                    )
                to_turn_id = InterviewRepository.insert_turn(
                    conn, interview, next_turn_index, plan[next_plan], plan_index=next_plan
                )
                state["plan_cursor"] = next_plan
                fields: dict[str, Any] = {
                    "current_turn_index": next_turn_index,
                    "orchestration_json": _dump(state),
                }
                if swapped:
                    fields["plan_json"] = json.dumps(plan, separators=(",", ":"))
                self._cas(conn, interview, **fields)
            else:  # end
                if decision.target_difficulty:
                    state["target_difficulty"] = decision.target_difficulty
                self._cas(
                    conn,
                    interview,
                    status="completed",
                    ended_at=utcnow(),
                    orchestration_json=_dump(state),
                )
            InterviewRepository.insert_decision(
                conn,
                interview,
                actor="orchestrator",
                action=decision.action,
                reason_code=decision.reason_code,
                reason=decision.reason,
                from_turn_id=current["turn_id"] if current else None,
                to_turn_id=to_turn_id,
                signals=decision.signals,
            )
        return self.detail(owner_id, interview_id)

    def _question_row(self, owner_id: str, turn: dict[str, Any]) -> dict[str, Any]:
        if not turn.get("question_id"):
            return {}
        from app.questions.repository import QuestionRepository

        return QuestionRepository(self.repo.db).get(owner_id, turn["question_id"]) or {}

    def _decision_context(
        self,
        owner_id: str,
        interview: InterviewRow,
        state: dict[str, Any],
        current: dict[str, Any],
        root: dict[str, Any],
        item_turns: list[dict[str, Any]],
        decisions: list[dict[str, Any]],
    ) -> orch.DecisionContext:
        answers = self.repo.answers_for_interview(owner_id, interview.interview_id)
        evaluations = self.repo.latest_evaluations(owner_id, interview.interview_id)
        answer = answers.get(current["turn_id"])
        evaluation = evaluations.get(answer["answer_id"]) if answer else None
        result = (
            json.loads(evaluation["result_json"])
            if evaluation and evaluation.get("result_json")
            else None
        )
        root_answer = answers.get(root["turn_id"])
        root_eval = evaluations.get(root_answer["answer_id"]) if root_answer else None
        item_band = None
        if root_eval and root_eval["status"] == "completed" and root_eval.get("result_json"):
            root_result = json.loads(root_eval["result_json"])
            if root_result.get("assessable", True):
                item_band = root_result.get("band")
        cursor = int(state.get("plan_cursor", 0))
        probes_used = frozenset(
            str(d["signals"].get("probe_key"))
            for d in decisions
            if d["action"] in {"follow_up", "clarify"}
            and d["signals"].get("plan_index") == cursor
            and d["signals"].get("probe_key")
        )
        item_text = " ".join(
            answers[t["turn_id"]]["answer_text"] for t in item_turns if t["turn_id"] in answers
        )
        bounds = state.get("difficulty_bounds")
        return orch.DecisionContext(
            adaptive=bool(state.get("adaptive")),
            plan_length=len(interview.plan),
            plan_cursor=cursor,
            turn=orch.TurnSignals(
                turn_id=current["turn_id"],
                kind=current.get("turn_kind") or "question",
                status=current["status"],
                plan_index=cursor,
                category=current.get("question_category"),
                answer_text=answer["answer_text"] if answer else "",
                item_answer_text=item_text,
                expected_concepts=tuple(
                    self._question_row(owner_id, root).get("expected_concepts") or ()
                ),
                evaluation_status=evaluation["status"] if evaluation else None,
                evaluation_result=result,
                item_band=item_band,
            ),
            follow_ups_for_item=sum(
                1 for t in item_turns if (t.get("turn_kind") or "question") != "question"
            ),
            max_follow_ups_per_question=int(state.get("max_follow_ups_per_question", 0)),
            probes_used=probes_used,
            elapsed_seconds=_seconds_since(interview.started_at) or 0,
            time_budget_seconds=state.get("time_budget_seconds"),
            target_difficulty=state.get("target_difficulty"),
            difficulty_bounds=tuple(bounds) if bounds else None,  # type: ignore[arg-type]
        )

    def request_clarification(
        self,
        owner_id: str,
        interview_id: str,
        turn_id: str,
        message: str | None,
        expected: int | None,
    ) -> InterviewDetail:
        """Candidate asks what the open question means. The reply is a rule-based restatement
        with guidance; it never reveals the expected concepts."""
        interview = self._load(owner_id, interview_id)
        self._check_version(interview, expected)
        if interview.status != "active":
            raise ConflictError("interview_not_active", "Interview is not active.")
        turn = self.repo.get_turn(owner_id, interview_id, turn_id)
        if turn is None:
            raise NotFoundError("turn_not_found", "Question not found in this interview.")
        if turn["turn_index"] != interview.current_turn_index or turn["status"] != "asked":
            raise ConflictError("turn_not_open", "This question is no longer open.")
        asked = [
            d
            for d in self.repo.list_decisions(owner_id, interview_id)
            if d["actor"] == "candidate"
            and d["action"] == "clarify"
            and d["from_turn_id"] == turn_id
        ]
        if len(asked) >= orch.MAX_CLARIFICATIONS_PER_TURN:
            raise ConflictError(
                "clarification_limit",
                "You already asked for clarification on this question. Answer as best you can.",
            )
        kind = turn.get("turn_kind") or "question"
        if kind == "question":
            hint = self._question_row(owner_id, turn).get("context_hint") or ""
            response = orch.clarification_text(
                turn["question_text"], turn["question_category"], hint
            )
        else:
            response = (
                "This follow-up is about one specific part of your previous answer. "
                + orch.guidance_for(turn["question_category"])
            )
        request_text = (message or "").strip()[:500] or None
        with self.repo.db.connection() as conn:
            InterviewRepository.insert_decision(
                conn,
                interview,
                actor="candidate",
                action="clarify",
                reason_code="candidate_request",
                reason="You asked for clarification.",
                from_turn_id=turn_id,
                to_turn_id=turn_id,
                signals={"plan_index": _plan_index(turn), "turn_kind": kind},
                request_text=request_text,
                response_text=response,
            )
            self._cas(conn, interview)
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
            if interview.status == "active":
                InterviewRepository.insert_decision(
                    conn,
                    interview,
                    actor="candidate",
                    action="end",
                    reason_code="ended_by_candidate" if target == "completed" else "abandoned",
                    reason="You ended the interview."
                    if target == "completed"
                    else "You abandoned the interview.",
                    signals={"plan_index": _state(interview).get("plan_cursor", 0)},
                )
        self.repo.delete_unused_voice_takes(owner_id, interview_id)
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
    def decisions(self, owner_id: str, interview_id: str) -> list[DecisionView]:
        self._load(owner_id, interview_id)
        return [_decision_view(d) for d in self.repo.list_decisions(owner_id, interview_id)]

    def detail(self, owner_id: str, interview_id: str) -> InterviewDetail:
        interview = self._load(owner_id, interview_id)
        answers = self.repo.answers_for_interview(owner_id, interview_id)
        voice = self.repo.voice_details(
            owner_id, [a["session_id"] for a in answers.values() if a.get("session_id")]
        )
        evaluations = self.repo.latest_evaluations(owner_id, interview_id)
        decisions = self.repo.list_decisions(owner_id, interview_id)
        clarifications: dict[str, list[ClarificationView]] = {}
        for d in decisions:
            if d["actor"] == "candidate" and d["action"] == "clarify" and d["from_turn_id"]:
                clarifications.setdefault(d["from_turn_id"], []).append(
                    ClarificationView(
                        request_text=d.get("request_text"),
                        response_text=d.get("response_text") or "",
                        created_at=d["created_at"],
                    )
                )
        turns: list[TurnView] = []
        for t in self.repo.list_turns(owner_id, interview_id):
            answer = answers.get(t["turn_id"])
            evaluation = evaluations.get(answer["answer_id"]) if answer else None
            turns.append(
                TurnView(
                    turn_id=t["turn_id"],
                    turn_index=t["turn_index"],
                    status=t["status"],
                    turn_kind=t.get("turn_kind") or "question",
                    parent_turn_id=t.get("parent_turn_id"),
                    plan_index=_plan_index(t),
                    clarifications=clarifications.get(t["turn_id"], []),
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
                        voice_session_id=answer.get("session_id"),
                        transcript_edited=bool(answer.get("transcript_edited") or 0),
                        communication=voice.get(answer.get("session_id") or "", (None, None))[0],
                        presentation=voice.get(answer.get("session_id") or "", (None, None))[1],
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
        state = _state(interview)
        budget = state.get("time_budget_seconds")
        if interview.started_at:
            end_iso = interview.ended_at
            elapsed = (
                _seconds_between(interview.started_at, end_iso)
                if end_iso
                else _seconds_since(interview.started_at)
            )
        else:
            elapsed = None
        last = next(
            (d for d in reversed(decisions) if d["actor"] == "orchestrator"),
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
            orchestration=OrchestrationView(
                adaptive=bool(state.get("adaptive")),
                max_follow_ups_per_question=int(state.get("max_follow_ups_per_question", 0)),
                follow_ups_used=sum(1 for t in turns if t.turn_kind != "question"),
                time_budget_seconds=budget,
                elapsed_seconds=elapsed,
                time_left_seconds=max(0, budget - elapsed)
                if budget is not None and elapsed is not None
                else None,
                target_difficulty=state.get("target_difficulty"),
                difficulty_bounds=state.get("difficulty_bounds"),
                plan_cursor=int(state.get("plan_cursor", 0)),
            ),
            coverage=_coverage(interview.plan, turns),
            last_decision=_decision_view(last) if last else None,
        )


def _seconds_between(start_iso: str, end_iso: str) -> int | None:
    try:
        start = datetime.fromisoformat(start_iso)
        end = datetime.fromisoformat(end_iso)
    except ValueError:
        return None
    return max(0, int((end - start).total_seconds()))


def _coverage(plan: list[dict[str, Any]], turns: list[TurnView]) -> list[CoverageItem]:
    """Per question type: planned vs asked/answered/assessed. A planned question that was
    never assessed is reported as such, not as a weakness."""
    from app.questions.metadata import DEFAULT_COMPETENCIES

    categories: list[str] = []
    for item in plan:
        cat = item.get("category") or "general"
        if cat not in categories:
            categories.append(cat)
    out: list[CoverageItem] = []
    for cat in categories:
        planned = sum(1 for item in plan if (item.get("category") or "general") == cat)
        cat_turns = [t for t in turns if (t.question_category or "general") == cat]
        items: dict[int, list[TurnView]] = {}
        for t in cat_turns:
            items.setdefault(t.plan_index if t.plan_index is not None else t.turn_index, []).append(
                t
            )
        answered = assessed = 0
        scores: list[int] = []
        for group in items.values():
            if any(t.status == "answered" for t in group):
                answered += 1
            group_assessed = False
            for t in group:
                ev = t.evaluation
                if (
                    ev
                    and ev.status == "completed"
                    and ev.result
                    and ev.result.get("assessable", True)
                ):
                    score = ev.result.get("overall_score")
                    if isinstance(score, int | float):
                        scores.append(int(score))
                        group_assessed = True
            assessed += 1 if group_assessed else 0
        out.append(
            CoverageItem(
                category=cat,
                competencies=list(DEFAULT_COMPETENCIES.get(cat, [])),
                planned=planned,
                asked=sum(1 for t in cat_turns if t.turn_kind == "question"),
                answered=answered,
                assessed=assessed,
                follow_ups=sum(1 for t in cat_turns if t.turn_kind != "question"),
                average_score=round(sum(scores) / len(scores)) if scores else None,
            )
        )
    return out


def _decision_view(d: dict[str, Any]) -> DecisionView:
    return DecisionView(
        decision_id=d["decision_id"],
        sequence=int(d["sequence"]),
        actor=d["actor"],
        action=d["action"],
        reason_code=d["reason_code"],
        reason=d["reason"],
        from_turn_id=d.get("from_turn_id"),
        to_turn_id=d.get("to_turn_id"),
        signals=d.get("signals") or {},
        created_at=d["created_at"],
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
