"""Adaptive interview orchestrator (WP7).

After each closed turn the orchestrator picks exactly one next action and records why:

* ``follow_up``     probe a gap in the answer (missing concept, weak rubric dimension,
                    a quoted incorrect claim, or a missing STAR element);
* ``clarify``       re-ask the question with guidance when the answer was too thin to judge;
* ``next_question`` move to the next planned question (difficulty may shift within bounds);
* ``end``           the plan is complete or the time budget is used up.

The decision is deterministic and rule-based: no LLM call, so it never blocks on a provider
and the same inputs always give the same decision (testable, auditable). When the rubric
evaluation of the answer is not finished yet, the orchestrator does not wait: it decides
from deterministic signals (expected concepts present in the text, STAR markers, length)
and says so in ``signals.source``.

Follow-up wording comes from fixed templates. It may quote the candidate's own words or name
an expected concept of the question; it never states facts about the candidate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.evaluation.scoring import MIN_ASSESSABLE_WORDS, concept_in_answer

DIFFICULTY_ORDER = ("junior", "mid", "senior", "staff")
STAR_TYPES = {"behavioral", "leadership", "hr"}

# Time reserved before a probe is worth asking, and per remaining planned question.
FOLLOW_UP_MIN_SECONDS = 60
RESERVE_PER_REMAINING_QUESTION_SECONDS = 60
DEFAULT_SECONDS_PER_QUESTION = 120
TIME_BUDGET_FACTOR = 1.5
MAX_CLARIFICATIONS_PER_TURN = 2
ACTIONS = ("next_question", "follow_up", "clarify", "end")

CATEGORY_GUIDANCE: dict[str, str] = {
    "behavioral": (
        "Pick one real situation. Briefly set the scene, say what you personally did, "
        "and finish with the result and what you learned."
    ),
    "technical": (
        "Explain your approach, the key ideas behind it, and the trade-offs or edge cases "
        "you would watch for."
    ),
    "system_design": (
        "Start with the requirements and expected scale, outline the main components, then "
        "discuss trade-offs and how the design copes with failures and growth."
    ),
    "leadership": (
        "Describe a concrete case where you set direction or influenced people, the decisions "
        "you made, and how it turned out."
    ),
    "hr": "Answer specifically and honestly: what motivates you and why this role fits you.",
}
GENERIC_GUIDANCE = "Answer with a specific, concrete example and explain your reasoning."

# Rubric dimension -> follow-up template (weak dimension probes).
DIMENSION_PROBES: dict[str, str] = {
    "correctness": "Let's check the details: can you walk me through why that approach works?",
    "depth": "Can you go one level deeper on how that works under the hood?",
    "problem_solving": (
        "How would you break this problem down, and how would you debug it if it failed?"
    ),
    "requirements": "Before the design: what requirements and scale assumptions are you making?",
    "architecture": "Can you walk me through the main components and how data flows between them?",
    "trade_offs": (
        "What trade-offs did you consider, and why pick this option over the alternatives?"
    ),
    "scalability_reliability": (
        "How would this hold up at ten times the load, and what would fail first?"
    ),
    "situation_task": "Can you set the scene: what was the context and what was at stake?",
    "actions_ownership": "What did you personally do, step by step?",
    "results_impact": "What was the outcome, and how did you know it worked?",
    "reflection": "Looking back, what would you do differently next time?",
    "direction_decisions": "What decision did you make, and how did you choose it?",
    "people_stakeholders": "How did you bring the people involved along with you?",
    "outcomes": "What changed as a result, and how did you measure it?",
    "motivation_fit": "What specifically draws you to this role?",
    "self_awareness": "What did that experience teach you about how you work?",
}
STAR_PROBES: dict[str, tuple[str, str]] = {
    # missing element -> (probe key, template)
    "result": ("star:result", DIMENSION_PROBES["results_impact"]),
    "action": ("star:action", DIMENSION_PROBES["actions_ownership"]),
    "situation": ("star:situation", DIMENSION_PROBES["situation_task"]),
}


@dataclass(frozen=True)
class TurnSignals:
    """What the orchestrator knows about the turn that was just closed."""

    turn_id: str
    kind: str  # question | follow_up | clarification
    status: str  # answered | skipped
    plan_index: int
    category: str | None
    answer_text: str = ""
    # Answers of every turn under the same plan item (main question + its follow-ups).
    item_answer_text: str = ""
    expected_concepts: tuple[str, ...] = ()
    evaluation_status: str | None = None  # pending | running | completed | failed | None
    evaluation_result: dict[str, Any] | None = None
    # Evaluation of the item's main question, used for difficulty adaptation.
    item_band: str | None = None

    @property
    def word_count(self) -> int:
        return len(self.answer_text.split())

    @property
    def rubric_result(self) -> dict[str, Any] | None:
        """The completed rubric evaluation (WP6 schema), or None. Interim rule-based results
        carry no rubric judgement, so decisions fall back to deterministic signals."""
        result = self.evaluation_result
        if self.evaluation_status == "completed" and result and result.get("schema_version"):
            return result
        return None


@dataclass(frozen=True)
class DecisionContext:
    adaptive: bool
    plan_length: int
    plan_cursor: int
    turn: TurnSignals
    follow_ups_for_item: int
    max_follow_ups_per_question: int
    probes_used: frozenset[str] = frozenset()
    elapsed_seconds: int = 0
    time_budget_seconds: int | None = None
    target_difficulty: str | None = None
    difficulty_bounds: tuple[str, str] | None = None


@dataclass(frozen=True)
class Probe:
    key: str
    text: str
    reason_code: str
    reason: str


@dataclass
class Decision:
    action: str
    reason_code: str
    reason: str
    signals: dict[str, Any] = field(default_factory=dict)
    question_text: str | None = None  # for follow_up / clarify
    probe_key: str | None = None
    target_difficulty: str | None = None


# --------------------------------------------------------------------------- helpers
def difficulty_bounds(difficulty: str | None) -> tuple[str, str] | None:
    """One level either side of the requested difficulty; None disables adaptation."""
    if difficulty not in DIFFICULTY_ORDER:
        return None
    i = DIFFICULTY_ORDER.index(difficulty)
    return DIFFICULTY_ORDER[max(0, i - 1)], DIFFICULTY_ORDER[min(len(DIFFICULTY_ORDER) - 1, i + 1)]


def shift_difficulty(
    current: str | None, band: str | None, bounds: tuple[str, str] | None
) -> str | None:
    """Strong answer -> one step harder, weak -> one step easier, always within bounds."""
    if current not in DIFFICULTY_ORDER or bounds is None or band not in {"strong", "weak"}:
        return current
    lo, hi = (DIFFICULTY_ORDER.index(b) for b in bounds)
    i = DIFFICULTY_ORDER.index(current) + (1 if band == "strong" else -1)
    return DIFFICULTY_ORDER[min(max(i, lo), hi)]


def default_time_budget(plan: list[dict[str, Any]]) -> int:
    seconds = sum(
        int(item.get("target_duration_seconds") or DEFAULT_SECONDS_PER_QUESTION) for item in plan
    )
    return int(math.ceil(seconds * TIME_BUDGET_FACTOR / 60.0)) * 60


def guidance_for(category: str | None) -> str:
    return CATEGORY_GUIDANCE.get(category or "", GENERIC_GUIDANCE)


def clarification_text(question_text: str, category: str | None, context_hint: str = "") -> str:
    """Interviewer restatement. Never reveals the expected concepts of the question."""
    parts = [guidance_for(category)]
    if context_hint.strip():
        parts.insert(0, context_hint.strip())
    return " ".join(parts)


def _insufficient(turn: TurnSignals) -> bool:
    if turn.rubric_result is not None:
        return not turn.rubric_result.get("assessable", True)
    return turn.word_count < MIN_ASSESSABLE_WORDS


def _short(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def choose_probe(turn: TurnSignals, used: frozenset[str]) -> tuple[Probe | None, str]:
    """Pick the most useful gap to probe. Returns (probe, signal source)."""
    result = turn.rubric_result
    if result is not None and result.get("assessable", True):
        for claim in result.get("incorrect_claims") or []:
            key = f"claim:{_short(str(claim.get('quote', '')), 60).lower()}"
            if claim.get("severity") == "major" and key not in used:
                quote = _short(str(claim.get("quote", "")), 140)
                return (
                    Probe(
                        key,
                        f'You said "{quote}". Can you double-check that and explain '
                        "your reasoning?",
                        "incorrect_claim",
                        "The evaluation flagged a claim in your answer that looks incorrect.",
                    ),
                    "evaluation",
                )
        if result.get("band") != "strong":
            for concept in result.get("missing_concepts") or []:
                key = f"concept:{str(concept).lower()}"
                if key not in used and not concept_in_answer(str(concept), turn.item_answer_text):
                    return _concept_probe(str(concept), key, from_evaluation=True), "evaluation"
            assessed = [
                d
                for d in result.get("dimension_scores") or []
                if d.get("status") == "assessed" and d.get("score") is not None
            ]
            for dim in sorted(assessed, key=lambda d: (d["score"], -float(d.get("weight", 0)))):
                key = f"dimension:{dim['dimension']}"
                if dim["score"] <= 1 and key not in used and dim["dimension"] in DIMENSION_PROBES:
                    label = dim.get("label") or dim["dimension"]
                    return (
                        Probe(
                            key,
                            DIMENSION_PROBES[dim["dimension"]],
                            "weak_dimension",
                            f"Your answer scored low on {label.lower()}.",
                        ),
                        "evaluation",
                    )
        return None, "evaluation"

    # No rubric evaluation (pending, running, failed or interim): deterministic signals only.
    for concept in turn.expected_concepts:
        key = f"concept:{concept.lower()}"
        if key not in used and not concept_in_answer(concept, turn.item_answer_text):
            return _concept_probe(concept, key), "deterministic"
    if turn.category in STAR_TYPES:
        from app.pipeline.coaching_engine import evaluate_star_framework

        star = evaluate_star_framework(turn.item_answer_text)
        detected = {
            "result": star.result_detected,
            "action": star.action_detected,
            "situation": star.situation_detected or star.task_detected,
        }
        for element in ("result", "action", "situation"):
            key, template = STAR_PROBES[element]
            if not detected[element] and key not in used:
                return (
                    Probe(
                        key,
                        template,
                        "missing_star_element",
                        f"Your answer did not clearly cover the {element}.",
                    ),
                    "deterministic",
                )
    return None, "deterministic"


def _concept_probe(concept: str, key: str, from_evaluation: bool = False) -> Probe:
    reason = (
        f"The evaluation found that your answer did not cover {concept}."
        if from_evaluation
        else f"Your answer did not cover {concept}, which this question expects."
    )
    return Probe(
        key,
        f"Let's go one step deeper: how does {concept} factor into your approach here?",
        "missing_concept",
        reason,
    )


# --------------------------------------------------------------------------- decision
def decide(ctx: DecisionContext) -> Decision:
    """Choose the next action for an interview whose current turn has just closed."""
    turn = ctx.turn
    remaining = max(0, ctx.plan_length - (ctx.plan_cursor + 1))
    time_left = (
        None if ctx.time_budget_seconds is None else ctx.time_budget_seconds - ctx.elapsed_seconds
    )
    signals: dict[str, Any] = {
        "turn_kind": turn.kind,
        "turn_status": turn.status,
        "word_count": turn.word_count,
        "evaluation_status": turn.evaluation_status,
        "remaining_planned_questions": remaining,
        "follow_ups_for_question": ctx.follow_ups_for_item,
        "elapsed_seconds": ctx.elapsed_seconds,
        "time_left_seconds": time_left,
        "adaptive": ctx.adaptive,
    }
    if turn.rubric_result:
        signals["band"] = turn.rubric_result.get("band")
        signals["overall_score"] = turn.rubric_result.get("overall_score")

    def move_on(code: str, reason: str) -> Decision:
        target = ctx.target_difficulty
        if ctx.adaptive and turn.item_band is not None:
            target = shift_difficulty(ctx.target_difficulty, turn.item_band, ctx.difficulty_bounds)
            if target != ctx.target_difficulty:
                signals["difficulty_change"] = [ctx.target_difficulty, target]
        if remaining == 0:
            return Decision(
                "end",
                "plan_complete",
                "All planned questions are done.",
                signals,
                None,
                None,
                target,
            )
        return Decision("next_question", code, reason, signals, None, None, target)

    if time_left is not None and time_left <= 0:
        return Decision("end", "time_budget_reached", "The time budget is used up.", signals)
    if not ctx.adaptive:
        return move_on("planned_order", "Fixed order: next planned question.")
    if turn.status == "skipped":
        return move_on("skipped", "You skipped this question, so we move on.")

    probe_budget = ctx.follow_ups_for_item < ctx.max_follow_ups_per_question
    reserve = FOLLOW_UP_MIN_SECONDS + remaining * RESERVE_PER_REMAINING_QUESTION_SECONDS
    time_ok = time_left is None or time_left >= reserve

    if turn.kind == "question" and _insufficient(turn):
        if probe_budget and time_ok:
            signals["source"] = "evaluation" if turn.rubric_result else "deterministic"
            return Decision(
                "clarify",
                "insufficient_answer",
                "The answer was too short to judge, so the question is asked again with guidance.",
                signals,
                question_text=f"Let me clarify. {guidance_for(turn.category)}",
                probe_key="clarify",
            )

    probe, source = choose_probe(turn, ctx.probes_used) if probe_budget else (None, None)
    if source:
        signals["source"] = source
    if probe is not None:
        if time_ok:
            return Decision(
                "follow_up",
                probe.reason_code,
                probe.reason,
                signals,
                question_text=probe.text,
                probe_key=probe.key,
            )
        signals["skipped_probe"] = probe.reason_code
        return move_on(
            "time_reserved",
            "A follow-up would help, but the remaining time is kept for the planned questions.",
        )
    if not probe_budget and ctx.max_follow_ups_per_question > 0:
        return move_on("follow_up_limit", "Follow-up limit for this question reached.")
    if turn.evaluation_status in {"pending", "running"}:
        return move_on(
            "evaluation_pending",
            "No gap found from the text; the full evaluation is still running, so the plan "
            "continues without waiting.",
        )
    if turn.evaluation_status == "failed":
        return move_on("evaluation_failed", "Evaluation failed; continuing with the plan.")
    if turn.rubric_result is None:
        return move_on("answer_complete", "No gap found in the answer text; next question.")
    return move_on("answer_complete", "The answer covered what this question needs.")
