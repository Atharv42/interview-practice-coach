"""Evaluation benchmark: labelled cases, a replay router and the agreement checks.

Each case in ``tests/fixtures/eval_benchmark/cases.jsonl`` has a question, an answer, a label
(strong, partial, incorrect, valid_alternative, insufficient, injection), a recorded model
response, and expectations (score range, assessable, major wrong claims, concepts, warnings).

* Replay mode (CI) feeds the recorded responses through the real guards, so it tests the
  deterministic layer and the rubric wiring without network or keys.
* Live mode (``scripts/run_eval_benchmark.py --live``) sends the same cases to the configured
  provider and reports how often its judgement agrees with the labels.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.evaluation.evaluator import RubricEvaluator
from app.evaluation.schema import RubricJudgement
from app.evaluation.scoring import EvaluationContext
from app.llm.base import LLMResponse

DEFAULT_CASES = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "eval_benchmark" / "cases.jsonl"
)
_CONFIDENCE = ("low", "medium", "high")


def load_cases(path: Path = DEFAULT_CASES) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class ReplayRouter:
    """Returns the case's recorded response. Counts calls so tests can assert none were made."""

    def __init__(self, recorded: dict[str, Any] | None) -> None:
        self.recorded = recorded
        self.calls = 0

    @property
    def is_configured(self) -> bool:
        return True

    def generate_structured(self, request, schema):
        self.calls += 1
        if self.recorded is None:
            raise AssertionError("no recorded response for a case that reached the model")
        parsed = schema.model_validate(self.recorded)
        return parsed, LLMResponse(text="", provider="replay", model="recorded")


def context_for(case: dict[str, Any]) -> EvaluationContext:
    return EvaluationContext(
        question_text=case["question"],
        answer_text=case["answer"],
        question_type=case["question_type"],
        expected_concepts=tuple(case.get("expected_concepts") or ()),
        owner_id="benchmark",
    )


@dataclass
class CaseOutcome:
    case_id: str
    label: str
    question_type: str
    result: dict[str, Any]
    llm_called: bool
    failures: list[str] = field(default_factory=list)


def check(case: dict[str, Any], result: dict[str, Any], llm_called: bool) -> list[str]:
    """Return human-readable reasons the result disagrees with the case's expectations."""
    e = case["expect"]
    fails: list[str] = []
    if result["assessable"] != e["assessable"]:
        fails.append(f"assessable={result['assessable']} expected {e['assessable']}")
    if e.get("llm_called") is False and llm_called:
        fails.append("model was called for an answer that should be rejected before it")
    overall = result.get("overall_score")
    if not e["assessable"]:
        if overall is not None:
            fails.append("unassessable answer received a score")
    else:
        if overall is None:
            fails.append("no overall score")
        else:
            if e.get("overall_min") is not None and overall < e["overall_min"]:
                fails.append(f"overall {overall} < {e['overall_min']}")
            if e.get("overall_max") is not None and overall > e["overall_max"]:
                fails.append(f"overall {overall} > {e['overall_max']}")
    majors = sum(1 for c in result.get("incorrect_claims", []) if c.get("severity") == "major")
    if majors < e.get("major_claims_min", 0):
        fails.append(f"{majors} major incorrect claims, expected >= {e['major_claims_min']}")
    missing = {m.lower() for m in result.get("missing_concepts", [])}
    for concept in e.get("missing_includes", []):
        if concept.lower() not in missing:
            fails.append(f"missing_concepts lacks {concept!r}")
    for concept in e.get("missing_excludes", []):
        if concept.lower() in missing:
            fails.append(f"missing_concepts wrongly lists {concept!r}")
    for warning in e.get("warnings_include", []):
        if warning not in result.get("warnings", []):
            fails.append(f"warning {warning!r} not raised")
    ceiling = e.get("confidence_max")
    if ceiling and _CONFIDENCE.index(result["confidence"]) > _CONFIDENCE.index(ceiling):
        fails.append(f"confidence {result['confidence']} above {ceiling}")
    return fails


def run_case(case: dict[str, Any], router: Any | None = None) -> CaseOutcome:
    replay = router is None
    router = router or ReplayRouter(case.get("recorded_response"))
    calls_before = getattr(router, "calls", 0)
    outcome = RubricEvaluator(lambda: router).evaluate(context_for(case))
    llm_called = (
        (getattr(router, "calls", 0) > calls_before)
        if replay
        else (outcome.evaluator == "rubric_llm")
    )
    return CaseOutcome(
        case_id=case["id"],
        label=case["label"],
        question_type=case["question_type"],
        result=outcome.result,
        llm_called=llm_called,
        failures=check(case, outcome.result, llm_called),
    )


def validate_recorded(case: dict[str, Any]) -> None:
    """Every recorded response must be a valid judgement (guards against fixture drift)."""
    if case.get("recorded_response") is not None:
        RubricJudgement.model_validate(case["recorded_response"])
