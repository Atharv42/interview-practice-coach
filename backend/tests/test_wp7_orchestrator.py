"""WP7 adaptive orchestrator: decision rules, logged reasons, follow-ups, clarifications,
time budget, difficulty bounds, coverage, and fixed-order compatibility."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_user_repo
from app.api.interviews import get_interview_repo
from app.interview import orchestrator as orch
from app.interview import service as service_module
from app.interview.repository import InterviewRepository
from app.main import app
from app.storage.database import CURRENT_SCHEMA_VERSION, Database, reset_database
from app.storage.user_repository import UserRepository

LONG = (
    "I would add a B-tree index on the email column so lookups stop scanning the whole table, "
    "then confirm with the query plan that the index is used and latency drops."
)


# ---------------------------------------------------------------- pure decision rules


def _turn(**overrides) -> orch.TurnSignals:
    base = {
        "turn_id": "t1",
        "kind": "question",
        "status": "answered",
        "plan_index": 0,
        "category": "technical",
        "answer_text": LONG,
        "item_answer_text": LONG,
        "expected_concepts": (),
        "evaluation_status": "pending",
    }
    base.update(overrides)
    return orch.TurnSignals(**base)


def _ctx(turn=None, **overrides) -> orch.DecisionContext:
    base = {
        "adaptive": True,
        "plan_length": 3,
        "plan_cursor": 0,
        "turn": turn or _turn(),
        "follow_ups_for_item": 0,
        "max_follow_ups_per_question": 1,
        "elapsed_seconds": 60,
        "time_budget_seconds": 1800,
        "target_difficulty": "mid",
        "difficulty_bounds": ("junior", "senior"),
    }
    base.update(overrides)
    return orch.DecisionContext(**base)


def _result(**overrides):
    base = {
        "schema_version": "evaluation-result-v1",
        "assessable": True,
        "band": "solid",
        "overall_score": 60,
        "missing_concepts": [],
        "incorrect_claims": [],
        "dimension_scores": [],
    }
    base.update(overrides)
    return base


def test_difficulty_bounds_and_shift_stay_within_one_level():
    assert orch.difficulty_bounds("mid") == ("junior", "senior")
    assert orch.difficulty_bounds("junior") == ("junior", "mid")
    assert orch.difficulty_bounds("staff") == ("senior", "staff")
    assert orch.difficulty_bounds(None) is None
    bounds = ("junior", "senior")
    assert orch.shift_difficulty("mid", "strong", bounds) == "senior"
    assert orch.shift_difficulty("senior", "strong", bounds) == "senior"  # capped
    assert orch.shift_difficulty("mid", "weak", bounds) == "junior"
    assert orch.shift_difficulty("junior", "weak", bounds) == "junior"
    assert orch.shift_difficulty("mid", "solid", bounds) == "mid"
    assert orch.shift_difficulty("mid", "strong", None) == "mid"


def test_default_time_budget_is_plan_time_with_headroom():
    plan = [{"target_duration_seconds": 120}, {"target_duration_seconds": 240}, {}]
    assert orch.default_time_budget(plan) == 720  # (120+240+120) * 1.5 = 720s


def test_fixed_order_and_plan_end():
    d = orch.decide(_ctx(adaptive=False, turn=_turn(answer_text="short")))
    assert (d.action, d.reason_code) == ("next_question", "planned_order")
    d = orch.decide(_ctx(adaptive=False, plan_cursor=2))
    assert (d.action, d.reason_code) == ("end", "plan_complete")


def test_time_budget_ends_the_interview():
    d = orch.decide(_ctx(elapsed_seconds=1800))
    assert (d.action, d.reason_code) == ("end", "time_budget_reached")
    assert d.signals["time_left_seconds"] == 0


def test_skipped_question_moves_on_without_probing():
    d = orch.decide(_ctx(turn=_turn(status="skipped", answer_text="", item_answer_text="")))
    assert (d.action, d.reason_code) == ("next_question", "skipped")


def test_short_answer_gets_a_clarification_but_not_on_a_follow_up():
    d = orch.decide(_ctx(turn=_turn(answer_text="Use an index.", item_answer_text="x")))
    assert (d.action, d.reason_code) == ("clarify", "insufficient_answer")
    assert d.question_text.startswith("Let me clarify.")
    d = orch.decide(
        _ctx(turn=_turn(kind="follow_up", answer_text="Not sure."), follow_ups_for_item=1)
    )
    assert d.action == "next_question"


def test_pending_evaluation_uses_deterministic_signals_and_does_not_block():
    turn = _turn(expected_concepts=("B-tree", "write overhead"))
    d = orch.decide(_ctx(turn=turn))
    assert (d.action, d.reason_code) == ("follow_up", "missing_concept")
    assert "write overhead" in d.question_text and d.probe_key == "concept:write overhead"
    assert d.signals["source"] == "deterministic"
    assert d.signals["evaluation_status"] == "pending"

    covered = _turn(expected_concepts=("B-tree",))
    d = orch.decide(_ctx(turn=covered))
    assert (d.action, d.reason_code) == ("next_question", "evaluation_pending")


def test_major_incorrect_claim_is_probed_with_the_candidates_own_words():
    result = _result(
        incorrect_claims=[{"quote": "B-tree index", "issue": "x", "severity": "major"}]
    )
    turn = _turn(evaluation_status="completed", evaluation_result=result)
    d = orch.decide(_ctx(turn=turn))
    assert (d.action, d.reason_code) == ("follow_up", "incorrect_claim")
    assert '"B-tree index"' in d.question_text
    assert d.signals["source"] == "evaluation"


def test_missing_concept_from_evaluation_unless_answer_is_strong():
    result = _result(missing_concepts=["write overhead"], band="developing")
    d = orch.decide(_ctx(turn=_turn(evaluation_status="completed", evaluation_result=result)))
    assert d.reason_code == "missing_concept"
    strong = _result(missing_concepts=["write overhead"], band="strong")
    d = orch.decide(_ctx(turn=_turn(evaluation_status="completed", evaluation_result=strong)))
    assert (d.action, d.reason_code) == ("next_question", "answer_complete")


def test_weak_dimension_probe_picks_the_lowest_score():
    dims = [
        {"dimension": "depth", "label": "Depth", "weight": 0.25, "score": 1, "status": "assessed"},
        {"dimension": "trade_offs", "label": "X", "weight": 0.1, "score": 0, "status": "assessed"},
        {"dimension": "correctness", "label": "C", "weight": 0.35, "score": None, "status": "n"},
    ]
    result = _result(dimension_scores=dims)
    d = orch.decide(_ctx(turn=_turn(evaluation_status="completed", evaluation_result=result)))
    assert (d.action, d.probe_key) == ("follow_up", "dimension:trade_offs")
    used = frozenset({"dimension:trade_offs"})
    d = orch.decide(
        _ctx(turn=_turn(evaluation_status="completed", evaluation_result=result), probes_used=used)
    )
    assert d.probe_key == "dimension:depth"


def test_interim_rule_based_result_is_not_treated_as_a_rubric_judgement():
    interim = {"overall_score": 70, "is_verified_scoring": False}  # no schema_version
    turn = _turn(
        evaluation_status="completed",
        evaluation_result=interim,
        expected_concepts=("write overhead",),
    )
    d = orch.decide(_ctx(turn=turn))
    assert (d.action, d.signals["source"]) == ("follow_up", "deterministic")
    short = _turn(evaluation_status="completed", evaluation_result=interim, answer_text="Index.")
    assert orch.decide(_ctx(turn=short)).action == "clarify"


def test_follow_up_limit_and_time_reserve():
    turn = _turn(expected_concepts=("write overhead",))
    d = orch.decide(_ctx(turn=turn, follow_ups_for_item=1))
    assert (d.action, d.reason_code) == ("next_question", "follow_up_limit")
    # 2 questions remain: needs 60 + 2*60 = 180s left for a probe.
    d = orch.decide(_ctx(turn=turn, elapsed_seconds=1800 - 150))
    assert (d.action, d.reason_code) == ("next_question", "time_reserved")
    assert d.signals["skipped_probe"] == "missing_concept"


def test_star_element_probe_for_behavioral_answers():
    text = (
        "Last year our team had a tense disagreement about the release plan for the payments "
        "service and I was asked to sort it out before the deadline."
    )
    turn = _turn(category="behavioral", answer_text=text, item_answer_text=text)
    d = orch.decide(_ctx(turn=turn))
    assert d.action == "follow_up" and d.reason_code == "missing_star_element"
    assert d.probe_key.startswith("star:")


def test_strong_answer_raises_next_difficulty_within_bounds():
    turn = _turn(
        evaluation_status="completed", evaluation_result=_result(band="strong"), item_band="strong"
    )
    d = orch.decide(_ctx(turn=turn))
    assert d.action == "next_question" and d.target_difficulty == "senior"
    assert d.signals["difficulty_change"] == ["mid", "senior"]
    d = orch.decide(_ctx(turn=turn, target_difficulty="senior"))
    assert d.target_difficulty == "senior" and "difficulty_change" not in d.signals


# ---------------------------------------------------------------- API integration


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "wp7.db"
    monkeypatch.setenv("PRACTICE_COACH_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPLOAD_TEMP_DIR", str(tmp_path / "up"))
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("AUTH_SECRET", "unit-test-signing-secret")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_ACCESS", "false")
    monkeypatch.setenv("ALLOW_OPEN_REGISTRATION", "true")
    monkeypatch.setenv("EVALUATION_KICK_INLINE", "false")  # evaluations stay pending
    monkeypatch.delenv("BETA_ACCESS_TOKEN", raising=False)
    reset_database()
    db = Database(db_path=str(db_path))
    repo = InterviewRepository(db=db)
    app.dependency_overrides[get_user_repo] = lambda: UserRepository(db=db)
    app.dependency_overrides[get_interview_repo] = lambda: repo
    with TestClient(app) as client:
        yield {"client": client, "db": db, "repo": repo, "monkeypatch": monkeypatch}
    app.dependency_overrides.clear()
    db.close()
    reset_database()


def _user(client, email):
    res = client.post("/api/v1/auth/register", json={"email": email, "password": "Password123!"})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _own_question(client, h, concepts=("B-tree", "write overhead")):
    res = client.post(
        "/api/v2/questions",
        json={
            "text": "Explain how you would speed up a slow lookup by email.",
            "question_type": "technical",
            "expected_concepts": list(concepts),
        },
        headers=h,
    )
    assert res.status_code == 201, res.text
    return res.json()["question_id"]


def _interview(client, h, **body):
    payload = {"role_title": "Backend Engineer"}
    payload.update(body)
    created = client.post("/api/v2/interviews", json=payload, headers=h)
    assert created.status_code == 201, created.text
    started = client.post(f"/api/v2/interviews/{created.json()['interview_id']}/start", headers=h)
    assert started.status_code == 200, started.text
    return started.json()


def _answer(client, h, interview, text=LONG):
    turn_id = interview["current_turn"]["turn_id"]
    res = client.post(
        f"/api/v2/interviews/{interview['interview_id']}/turns/{turn_id}/answer",
        json={"answer_text": text},
        headers={**h, "Idempotency-Key": f"key-{turn_id}"},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _next(client, h, interview):
    res = client.post(f"/api/v2/interviews/{interview['interview_id']}/next", headers=h)
    assert res.status_code == 200, res.text
    return res.json()


def _complete_evaluation(repo, interview_detail, turn_index, result):
    detail_turn = next(t for t in interview_detail["turns"] if t["turn_index"] == turn_index)
    evaluation_id = detail_turn["evaluation"]["evaluation_id"]
    repo.set_evaluation_status(
        evaluation_id, "completed", result_json=json.dumps(result), evaluator="test"
    )


def test_schema_v8_adds_decision_log_and_turn_columns(env):
    assert env["db"].get_schema_version() == CURRENT_SCHEMA_VERSION >= 8
    with env["db"].connection() as conn:
        conn.execute("SELECT COUNT(*) FROM interview_decisions").fetchone()
        conn.execute("SELECT turn_kind, parent_turn_id, plan_index FROM interview_turns").fetchall()
        conn.execute("SELECT orchestration_json FROM interviews").fetchall()


def test_follow_up_on_missing_concept_while_evaluation_is_pending(env):
    c = env["client"]
    h = _user(c, "follow@example.com")
    interview = _interview(c, h, question_ids=[_own_question(c, h)])
    assert interview["orchestration"]["adaptive"] is True
    assert interview["last_decision"]["action"] == "start"
    root_id = interview["current_turn"]["turn_id"]

    _answer(c, h, interview)  # mentions B-tree, not write overhead
    detail = _next(c, h, interview)
    turn = detail["current_turn"]
    assert turn["turn_kind"] == "follow_up" and turn["parent_turn_id"] == root_id
    assert turn["plan_index"] == 0 and turn["provenance"] == "orchestrator"
    assert "write overhead" in turn["question_text"]
    decision = detail["last_decision"]
    assert (decision["action"], decision["reason_code"]) == ("follow_up", "missing_concept")
    assert decision["signals"]["source"] == "deterministic"
    assert decision["signals"]["evaluation_status"] == "pending"
    assert detail["orchestration"]["follow_ups_used"] == 1
    assert detail["pending_evaluations"] == 1  # it did not wait for the evaluation

    _answer(c, h, detail, text=LONG + " Each extra index adds write overhead on inserts.")
    done = _next(c, h, detail)
    assert done["status"] == "completed"
    assert done["last_decision"]["reason_code"] == "plan_complete"
    coverage = done["coverage"][0]
    assert coverage["category"] == "technical"
    assert (coverage["planned"], coverage["answered"], coverage["follow_ups"]) == (1, 1, 1)
    assert coverage["assessed"] == 0 and coverage["average_score"] is None  # pending != weak

    log = c.get(f"/api/v2/interviews/{interview['interview_id']}/decisions", headers=h).json()
    assert [d["action"] for d in log["decisions"]] == ["start", "follow_up", "end"]
    assert [d["sequence"] for d in log["decisions"]] == [1, 2, 3]


def test_short_answer_is_clarified_then_the_plan_continues(env):
    c = env["client"]
    h = _user(c, "clarify@example.com")
    interview = _interview(c, h, question_ids=[_own_question(c, h)])
    _answer(c, h, interview, text="Add an index.")
    detail = _next(c, h, interview)
    turn = detail["current_turn"]
    assert turn["turn_kind"] == "clarification"
    assert "The question again: Explain how you would speed up" in turn["question_text"]
    assert "write overhead" not in turn["question_text"]  # never reveals expected concepts
    assert detail["last_decision"]["reason_code"] == "insufficient_answer"
    _answer(c, h, detail, text=LONG)
    assert _next(c, h, detail)["status"] == "completed"  # limit 1 per question reached


def test_fixed_order_and_zero_follow_ups_never_probe(env):
    c = env["client"]
    h = _user(c, "fixed@example.com")
    q1, q2 = _own_question(c, h), _own_question(c, h, ("idempotency key",))
    for body in ({"adaptive": False}, {"max_follow_ups_per_question": 0}):
        interview = _interview(c, h, question_ids=[q1, q2], **body)
        _answer(c, h, interview, text="Add an index.")
        detail = _next(c, h, interview)
        assert detail["current_turn"]["turn_kind"] == "question"
        assert detail["current_turn"]["plan_index"] == 1
    assert interview["orchestration"]["max_follow_ups_per_question"] == 0


def test_time_budget_ends_the_interview_at_the_next_decision(env):
    c = env["client"]
    h = _user(c, "time@example.com")
    q1, q2 = _own_question(c, h), _own_question(c, h, ("idempotency key",))
    interview = _interview(c, h, question_ids=[q1, q2], time_budget_minutes=5)
    assert interview["orchestration"]["time_budget_seconds"] == 300
    later = datetime.now(UTC) + timedelta(minutes=6)
    env["monkeypatch"].setattr(service_module, "_now", lambda: later)
    _answer(c, h, interview)
    detail = _next(c, h, interview)
    assert detail["status"] == "completed"
    assert detail["last_decision"]["reason_code"] == "time_budget_reached"
    assert detail["coverage"][0]["planned"] == 2 and detail["coverage"][0]["answered"] == 1

    unlimited = _interview(c, h, question_ids=[q1], time_budget_minutes=0)
    assert unlimited["orchestration"]["time_budget_seconds"] is None


def test_completed_evaluation_with_incorrect_claim_drives_the_follow_up(env):
    c = env["client"]
    h = _user(c, "claim@example.com")
    interview = _interview(c, h, question_ids=[_own_question(c, h, ())])
    _answer(c, h, interview)
    detail = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    claim = {"quote": "scanning the whole table", "issue": "x", "severity": "major"}
    _complete_evaluation(env["repo"], detail, 0, _result(incorrect_claims=[claim]))
    nxt = _next(c, h, interview)
    assert nxt["last_decision"]["reason_code"] == "incorrect_claim"
    assert nxt["last_decision"]["signals"]["source"] == "evaluation"
    assert '"scanning the whole table"' in nxt["current_turn"]["question_text"]


@pytest.mark.parametrize(("band", "target"), [("strong", "senior"), ("weak", "junior")])
def test_difficulty_adapts_within_bounds_by_swapping_bank_questions(env, band, target):
    c = env["client"]
    h = _user(c, f"adapt-{band}@example.com")
    interview = _interview(
        c,
        h,
        interview_type="technical",
        difficulty="mid",
        question_count=2,
        max_follow_ups_per_question=0,
    )
    assert interview["orchestration"]["difficulty_bounds"] == ["junior", "senior"]
    assert interview["current_turn"]["difficulty"] == "mid"
    _answer(c, h, interview)
    detail = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    _complete_evaluation(env["repo"], detail, 0, _result(band=band))
    nxt = _next(c, h, interview)
    assert nxt["orchestration"]["target_difficulty"] == target
    assert nxt["current_turn"]["difficulty"] == target
    signals = nxt["last_decision"]["signals"]
    assert signals["difficulty_change"] == ["mid", target]
    assert signals["question_swapped"]["in"] == nxt["current_turn"]["question_id"]


def test_candidate_clarification_is_logged_limited_and_owner_scoped(env):
    c = env["client"]
    h = _user(c, "ask@example.com")
    interview = _interview(c, h, question_ids=[_own_question(c, h)])
    iid, turn_id = interview["interview_id"], interview["current_turn"]["turn_id"]
    url = f"/api/v2/interviews/{iid}/turns/{turn_id}/clarify"

    res = c.post(url, json={"message": "Do you mean a SQL database?"}, headers=h)
    assert res.status_code == 200, res.text
    clar = res.json()["current_turn"]["clarifications"]
    assert len(clar) == 1 and clar[0]["request_text"] == "Do you mean a SQL database?"
    assert "trade-offs" in clar[0]["response_text"]
    assert "write overhead" not in clar[0]["response_text"]
    assert res.json()["last_decision"]["action"] == "start"  # candidate actions are separate

    assert c.post(url, headers=h).status_code == 200
    third = c.post(url, headers=h)
    assert third.status_code == 409 and third.json()["detail"]["code"] == "clarification_limit"

    other = _user(c, "other@example.com")
    assert c.post(url, headers=other).status_code == 404

    _answer(c, h, interview)
    closed = c.post(url, headers=h)
    assert closed.status_code == 409 and closed.json()["detail"]["code"] == "turn_not_open"

    log = c.get(f"/api/v2/interviews/{iid}/decisions", headers=h).json()["decisions"]
    assert [(d["actor"], d["action"]) for d in log] == [
        ("orchestrator", "start"),
        ("candidate", "clarify"),
        ("candidate", "clarify"),
    ]


def test_candidate_end_is_logged_and_delete_removes_decisions(env):
    c = env["client"]
    h = _user(c, "end@example.com")
    interview = _interview(c, h, question_ids=[_own_question(c, h)])
    iid = interview["interview_id"]
    ended = c.post(f"/api/v2/interviews/{iid}/complete", headers=h).json()
    assert ended["status"] == "completed"
    log = c.get(f"/api/v2/interviews/{iid}/decisions", headers=h).json()["decisions"]
    assert log[-1]["actor"] == "candidate" and log[-1]["reason_code"] == "ended_by_candidate"
    assert c.delete(f"/api/v2/interviews/{iid}", headers=h).status_code == 204
    with env["db"].connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM interview_decisions WHERE interview_id = ?", (iid,)
        ).fetchone()["n"]
    assert n == 0


def test_interview_created_before_wp7_runs_in_fixed_order(env):
    c = env["client"]
    h = _user(c, "legacy@example.com")
    q1, q2 = _own_question(c, h), _own_question(c, h, ("idempotency key",))
    interview = _interview(c, h, question_ids=[q1, q2])
    with env["db"].connection() as conn:
        conn.execute(
            "UPDATE interviews SET orchestration_json = '{}' WHERE interview_id = ?",
            (interview["interview_id"],),
        )
    detail = c.get(f"/api/v2/interviews/{interview['interview_id']}", headers=h).json()
    assert detail["orchestration"]["adaptive"] is False
    _answer(c, h, detail, text="Add an index.")
    nxt = _next(c, h, detail)
    assert nxt["current_turn"]["turn_kind"] == "question"
    assert nxt["current_turn"]["question_id"] == q2
    assert nxt["last_decision"]["reason_code"] == "planned_order"
