# Answer evaluation (WP6)

Each submitted answer gets one evaluation job. The job scores the answer against a versioned rubric and stores the result on the `evaluations` row (`result_json`), with `rubric_version`, `provider` and `model`.

## Rubrics

Rubrics are defined in `backend/app/evaluation/rubrics.py`, one per question type:

| Rubric | Dimensions (weight) |
| --- | --- |
| `technical-v1` | correctness 35, depth 25, problem solving 20, communication 20. Coding and algorithm reasoning are judged here. |
| `system_design-v1` | requirements 20, architecture 25, trade-offs 25, scalability and reliability 20, communication 10 |
| `behavioral-v1` | situation and task 20, actions and ownership 35, results and impact 25, reflection 10, communication 10 |
| `leadership-v1` | direction and decisions 25, people and stakeholders 30, outcomes 25, reflection 10, communication 10 |
| `hr-v1` | motivation and fit 40, self-awareness 30, professionalism 15, communication 15 |

Each dimension is scored 0 to 4. A question's `rubric_ref` selects its rubric. If you change the wording or weights, add a new version such as `technical-v2` and keep the old one, so that stored results can still be explained.

## How a score is produced

1. Answers under 12 words are never sent to a model. They are stored as **not scored** (`assessable: false`, warning `insufficient_evidence`).
2. If no LLM is configured, the interim structure-and-clarity feedback (`interim-coaching-v1`) is stored. It is labelled as not being a rubric score.
3. Otherwise, one structured LLM call returns a judgement: dimension scores, verbatim evidence quotes, strengths, weaknesses, concepts, incorrect claims, a deduction rationale, an example answer and a confidence level.
4. Deterministic guards then decide the final result:
   - A quote that is not in the answer is discarded.
   - A score above 2 with no remaining quote is capped at 2.
   - A major incorrect claim caps the correctness dimension at 1. Claims that don't quote the answer are discarded.
   - The overall score (0 to 100) is computed from the rubric weights. The model never gives it.
   - Expected concepts from the question are checked against the answer text.
   - Instruction-like text in the answer (for example "ignore previous instructions") is reported and lowers confidence to low. The answer is always sent inside `<candidate_answer>` as data, with look-alike tags removed and contact details redacted.
   - If fewer than half the dimensions are scored, the output is rejected and the job retries.
5. If the provider fails, the job retries with backoff and then marks the evaluation `failed` with no result. The candidate can retry with `POST /api/v2/interviews/answers/{answer_id}/evaluation/retry`.

The example answer is labelled as written by AI. The original heuristic STAR and clarity checks appear only as `structure_hints`, and they are not part of the score.

## Benchmark

`backend/tests/fixtures/eval_benchmark/cases.jsonl` holds 42 labelled cases: 8 for each question type (strong, partial, incorrect, a valid alternative approach, insufficient), plus 2 prompt-injection cases. Each case has a recorded model response and its expected outcome.

```bash
cd backend
python scripts/run_eval_benchmark.py          # replay recorded responses (runs in CI via pytest)
python scripts/run_eval_benchmark.py --live   # send the cases to the configured provider and report agreement
```

Live mode sends the synthetic benchmark answers to the provider and uses tokens. Use it when you change a rubric, the prompt or the model.
