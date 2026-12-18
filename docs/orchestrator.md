# Adaptive interview orchestrator (WP7)

The orchestrator decides what happens after each closed turn of a text interview. It lives in
`backend/app/interview/orchestrator.py` (pure decision rules) and is applied by
`InterviewService.advance()` (`POST /api/v2/interviews/{id}/next`). Voice mode (WP8) will call
the same service.

## Plan

At setup the interview gets a plan of `question_count` questions (explicit `question_ids`, then
job-context questions, then the approved bank, as in WP5) and an orchestration state stored in
`interviews.orchestration_json`:

| Setting | Default | Notes |
|---|---|---|
| `adaptive` | `true` | `false` = fixed order, no follow-ups, no difficulty changes |
| `max_follow_ups_per_question` | `1` (0–2) | follow-ups and system clarifications share this limit |
| `time_budget_seconds` | plan time × 1.5, rounded up to a minute | `time_budget_minutes` overrides; `0` = no limit |
| `difficulty_bounds` | requested level ± 1 | none when no level was chosen |
| `reserve` | up to 2× the plan from the bank | used only to swap bank questions for difficulty |

Interviews created before WP7 have no state and run in fixed order.

## Decision rules (in order)

1. **Time budget used up** → `end` (`time_budget_reached`). Checked only between turns, never
   while the candidate is answering.
2. **Fixed order** (`adaptive=false`) → `next_question` (`planned_order`) or `end` (`plan_complete`).
3. **Skipped** → move on (`skipped`).
4. **Answer too thin to judge** (main question only; rubric says not assessable, or fewer than
   12 words) → `clarify`: the question is asked again with type-specific guidance.
5. **Probe a gap** (`follow_up`), if the per-question limit and the time reserve allow it
   (60 s plus 60 s per remaining planned question). Priority:
   - with a completed rubric evaluation (WP6 result): a **major incorrect claim** (quoted from
     the answer), then a **missing concept** (unless the band is strong), then the **weakest
     dimension** scored 0–1 of 4;
   - otherwise (evaluation pending, running, failed or interim): the question's **expected
     concepts** not found in the answer text, then a missing **STAR** element (result, action,
     situation) for behavioral, leadership and HR questions.
   A probe already used for the same question is never repeated.
6. Otherwise **move on**: `next_question`, or `end` (`plan_complete`) after the last item.

The orchestrator never waits for an evaluation: if it is still running, the decision uses the
deterministic signals and records `signals.source = "deterministic"` and the evaluation status.

### Difficulty

When moving on, a completed, assessable evaluation of the item's main question shifts the target
difficulty: **strong** → one level up, **weak** → one level down, never outside the bounds. If the
next planned question is from the approved bank and a reserve question of the same type is closer
to the target, it is swapped in (`signals.question_swapped`). Explicitly chosen and job-context
questions are never swapped.

### Follow-up wording

Follow-ups come from fixed templates (`DIMENSION_PROBES`, concept and claim templates). They may
quote the candidate's own words or name a concept; they never state facts about the candidate.
No LLM call is made, so a provider outage cannot stall the interview. LLM-phrased follow-ups can
be added later behind the same decision.

## Candidate clarification

`POST /api/v2/interviews/{id}/turns/{turn_id}/clarify` with optional `{"message": "..."}`
(≤ 500 chars). Only the open question; at most 2 per turn (`409 clarification_limit`). The reply
is a rule-based restatement with the question's guidance hint and type-specific advice. It does
**not** answer arbitrary questions and never reveals the expected concepts.

## Decision log and coverage

Every decision is stored in `interview_decisions` (schema v8) with `actor`
(`orchestrator`/`candidate`), `action`, `reason_code`, human-readable `reason`, the turns it links
and the input `signals`. `GET /api/v2/interviews/{id}/decisions` returns the log; the interview
detail includes `last_decision`, `orchestration` (time left, follow-ups used, target difficulty)
and `coverage` per planned question type (planned, asked, answered, assessed, follow-ups, average
score). "Not assessed" means no scored evidence, not a weakness.

## Schema v8 (additive)

- `interview_decisions` table.
- `interview_turns.turn_kind` (`question`/`follow_up`/`clarification`), `parent_turn_id`,
  `plan_index`.
- `interviews.orchestration_json`.

Follow-up turns have `provenance = "orchestrator"`, no `question_id`, and are evaluated like any
other answer (no expected concepts of the parent are applied to them).
