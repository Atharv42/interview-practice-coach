"""Versioned rubric configurations, one per question type.

A rubric is data, not code: dimensions with weights and level descriptors on a 0-4 scale.
The rubric id (``technical-v1``) is what questions store in ``rubric_ref`` and what every
evaluation records as ``rubric_version``. A change in wording or weights gets a new version;
an old version stays here so stored evaluations remain explainable.
"""

from __future__ import annotations

from dataclasses import dataclass, field

MAX_SCORE = 4

# Shared level wording; each dimension adds its own description.
LEVELS = {
    0: "Not demonstrated, or wrong.",
    1: "Weak: mentioned but vague, mostly incorrect or unsupported.",
    2: "Partial: some correct, relevant content with clear gaps.",
    3: "Solid: correct and specific, minor gaps only.",
    4: "Strong: correct, specific, well reasoned, with concrete evidence.",
}


@dataclass(frozen=True)
class Dimension:
    id: str
    label: str
    weight: float
    description: str


@dataclass(frozen=True)
class Rubric:
    id: str  # e.g. "technical-v1"
    question_type: str
    title: str
    dimensions: tuple[Dimension, ...]
    rules: tuple[str, ...] = field(default_factory=tuple)
    # Dimension capped at 1 when the answer contains a major incorrect claim (if any).
    correctness_dimension: str | None = None
    # Whether STAR structure hints are useful for this type.
    star_hints: bool = False

    @property
    def version(self) -> str:
        return self.id

    def dimension_ids(self) -> list[str]:
        return [d.id for d in self.dimensions]


_COMMON_RULES = (
    "Judge only what the answer says. Do not reward confident tone, length or keywords alone.",
    "A different but valid approach earns full credit; do not penalise it for not matching "
    "the expected concepts word for word.",
    "Every score above 2 needs at least one short verbatim quote from the answer as evidence.",
    "If the answer is too short, off-topic or empty to judge, set assessable to false.",
)

RUBRICS: dict[str, Rubric] = {}


def _register(rubric: Rubric) -> Rubric:
    total = round(sum(d.weight for d in rubric.dimensions), 6)
    if total != 1.0:  # pragma: no cover - guarded at import time
        raise ValueError(f"Rubric {rubric.id} weights sum to {total}, expected 1.0")
    RUBRICS[rubric.id] = rubric
    return rubric


_register(
    Rubric(
        id="technical-v1",
        question_type="technical",
        title="Technical knowledge and reasoning",
        dimensions=(
            Dimension(
                "correctness",
                "Technical correctness",
                0.35,
                "Statements are technically accurate; no misconceptions.",
            ),
            Dimension(
                "depth",
                "Depth and specificity",
                0.25,
                "Goes beyond definitions: mechanisms, internals, concrete examples.",
            ),
            Dimension(
                "problem_solving",
                "Problem solving and trade-offs",
                0.20,
                "Reasons about alternatives, edge cases, costs and when to use what.",
            ),
            Dimension(
                "communication",
                "Clarity of explanation",
                0.20,
                "Structured, easy to follow, uses correct terminology.",
            ),
        ),
        rules=_COMMON_RULES
        + (
            "Coding and algorithm reasoning is judged here: correctness of the approach and "
            "its complexity matter more than syntax.",
            "List each factually wrong statement under incorrect_claims with a verbatim quote.",
        ),
        correctness_dimension="correctness",
    )
)

_register(
    Rubric(
        id="system_design-v1",
        question_type="system_design",
        title="System design",
        dimensions=(
            Dimension(
                "requirements",
                "Requirements and scope",
                0.20,
                "Clarifies functional and non-functional requirements, scale and constraints.",
            ),
            Dimension(
                "architecture",
                "Architecture",
                0.25,
                "Sensible components, data model and data flow for the stated requirements.",
            ),
            Dimension(
                "trade_offs",
                "Trade-offs",
                0.25,
                "Names alternatives and justifies choices (consistency, cost, latency, effort).",
            ),
            Dimension(
                "scalability_reliability",
                "Scalability and reliability",
                0.20,
                "Addresses bottlenecks, failure modes, caching, partitioning, observability.",
            ),
            Dimension(
                "communication",
                "Communication",
                0.10,
                "Walks through the design in a clear order.",
            ),
        ),
        rules=_COMMON_RULES
        + ("List technically wrong statements under incorrect_claims with a verbatim quote.",),
        correctness_dimension="architecture",
    )
)

_register(
    Rubric(
        id="behavioral-v1",
        question_type="behavioral",
        title="Behavioral (STAR)",
        dimensions=(
            Dimension(
                "situation_task",
                "Situation and task",
                0.20,
                "Sets the context and the candidate's own responsibility clearly.",
            ),
            Dimension(
                "actions_ownership",
                "Actions and ownership",
                0.35,
                "Specific actions the candidate personally took (I, not only we).",
            ),
            Dimension(
                "results_impact",
                "Results and impact",
                0.25,
                "Concrete outcome, ideally measurable, linked to the actions.",
            ),
            Dimension(
                "reflection",
                "Reflection",
                0.10,
                "What was learned or would be done differently.",
            ),
            Dimension(
                "communication",
                "Communication",
                0.10,
                "Concise, ordered, relevant to the question asked.",
            ),
        ),
        rules=_COMMON_RULES
        + ("Do not invent details of the story; judge only what the candidate described.",),
        star_hints=True,
    )
)

_register(
    Rubric(
        id="leadership-v1",
        question_type="leadership",
        title="Leadership",
        dimensions=(
            Dimension(
                "direction_decisions",
                "Direction and decisions",
                0.25,
                "Sets direction, makes and explains decisions under uncertainty.",
            ),
            Dimension(
                "people_stakeholders",
                "People and stakeholders",
                0.30,
                "Mentoring, alignment, handling disagreement, managing stakeholders.",
            ),
            Dimension(
                "outcomes",
                "Outcomes",
                0.25,
                "Concrete results for the team or the business.",
            ),
            Dimension(
                "reflection",
                "Reflection",
                0.10,
                "Lessons learned and how they changed the candidate's approach.",
            ),
            Dimension(
                "communication",
                "Communication",
                0.10,
                "Clear, structured, relevant.",
            ),
        ),
        rules=_COMMON_RULES,
        star_hints=True,
    )
)

_register(
    Rubric(
        id="hr-v1",
        question_type="hr",
        title="HR and motivation",
        dimensions=(
            Dimension(
                "motivation_fit",
                "Motivation and role fit",
                0.40,
                "Genuine, specific reasons that connect the candidate to the role.",
            ),
            Dimension(
                "self_awareness",
                "Self-awareness",
                0.30,
                "Honest about strengths, gaps and growth areas.",
            ),
            Dimension(
                "professionalism",
                "Professionalism",
                0.15,
                "Respectful, constructive framing (for example about past employers).",
            ),
            Dimension(
                "communication",
                "Communication",
                0.15,
                "Clear and concise.",
            ),
        ),
        rules=_COMMON_RULES,
        star_hints=True,
    )
)

DEFAULT_RUBRIC_ID = "technical-v1"


def rubric_for(question_type: str | None, rubric_ref: str | None = None) -> Rubric:
    """Pick the rubric a question references, else the latest for its type, else technical."""
    if rubric_ref and rubric_ref in RUBRICS:
        return RUBRICS[rubric_ref]
    for rubric in reversed(list(RUBRICS.values())):
        if rubric.question_type == question_type:
            return rubric
    return RUBRICS[DEFAULT_RUBRIC_ID]


def describe(rubric: Rubric) -> str:
    """Plain-text rubric for the evaluator prompt."""
    lines = [f"Rubric {rubric.id}: {rubric.title}", "Score each dimension 0-4:"]
    lines += [f"  {level} = {text}" for level, text in LEVELS.items()]
    lines.append("Dimensions:")
    for d in rubric.dimensions:
        lines.append(f"  - {d.id} ({d.label}, weight {d.weight:.2f}): {d.description}")
    lines.append("Rules:")
    lines += [f"  - {rule}" for rule in rubric.rules]
    return "\n".join(lines)
