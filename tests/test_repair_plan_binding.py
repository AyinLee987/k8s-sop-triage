"""Synthetic loop outputs must keep the model's decision, stored plan and applied action aligned."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
import test_recovery_baseline as baseline
import test_repair_route_capture as capture
from test_reflect_trials import record, window

from boutique import reflect
from triage import repair_routes

cli, lab = capture.cli, baseline.lab
FENCE = "```"


@pytest.fixture
def repaired(cli):
    home, cart = capture._body("GET /"), capture._body("GET /cart")
    data, prompts, _ = cli(home, home, cart, cart, capture._body())
    assert len(prompts) == len(data["rounds"]) == 2
    return data


def _digest(text):
    return sha256(text.encode("utf8")).hexdigest()


def _answer(rnd, plan):
    rnd["answer"] = f"先核对时延。\n{FENCE}json\n{json.dumps(plan, ensure_ascii=False)}\n{FENCE}\n"
    rnd["answer_sha256"] = _digest(rnd["answer"])


def _material(data, mode):
    if mode != "D":
        return reflect.material(data, "synthetic", mode)
    fix = {
        "before": window(60),
        "resolved": True,
        "steps": [{"n": 1, "operation": "独立调整", "observation": window(0)}],
    }
    return reflect.material(data, "synthetic", mode, fix=fix)


def _reject(data):
    with pytest.raises(ValueError):
        repair_routes.review(data)
    with pytest.raises(ValueError):
        _material(data, "C")


def test_loop_binds_each_model_answer_and_keeps_both_consumers_read_only(repaired):
    original = deepcopy(repaired)
    assert repaired["plan_revision"] == "holmes-plan-v1"
    for i, rnd in enumerate(repaired["rounds"], 1):
        assert rnd["round"] == i and rnd["answer_sha256"] == _digest(rnd["answer"])
        assert json.loads(rnd["answer"]) == rnd["plan"]
    assert repair_routes.review(repaired)["outcome"] == "resolved"
    assert all(_material(repaired, mode) for mode in "BCD")
    assert repaired == original


@pytest.mark.parametrize("reply,outcome", [("empty", "agent_stopped"), ("broken", "no_plan")])
def test_parse_failure_and_voluntary_stop_remain_separately_bound(lab, reply, outcome):
    status, data = lab.run(20, reply=reply, model_calls=1)
    (rnd,) = data["rounds"]
    assert status == 0 and data["plan_revision"] == "holmes-plan-v1"
    assert rnd["answer_sha256"] == _digest(rnd["answer"])
    assert repair_routes.review(data)["outcome"] == outcome
    assert _material(data, "C") and _material(data, "B")
    if reply == "empty":
        rnd["answer"] = "broken"
    else:
        rnd["answer"] = '{"actions":[]}'
    rnd["answer_sha256"] = _digest(rnd["answer"])
    _reject(data)


def test_wrong_parser_diagnostic_cannot_stand_in_for_the_actual_parse_failure(lab):
    _, data = lab.run(20, reply="broken", model_calls=1)
    data["rounds"][0]["plan_error"] = "a different reason"
    _reject(data)


@pytest.mark.parametrize(
    "damage", ["empty", "plan", "executed", "both", "explanation", "prefix", "bool", "float"]
)
def test_independent_substitutions_with_and_without_a_fresh_answer_digest(repaired, damage):
    first = repaired["rounds"][0]
    plan = first["plan"]
    plan.update(explanation="观察前端耗时", root_causes=[{"calls": [1]}])
    _answer(first, plan)
    assert _material(repaired, "C") and repair_routes.review(repaired)
    if damage == "empty":
        _answer(first, {"actions": []})
    elif damage == "explanation":
        plan["explanation"] = "调换后的说明"
    elif damage == "prefix":
        first["answer"] = first["answer"].replace("先核对时延", "另一条分析")
    elif damage in ("bool", "float"):
        changed = deepcopy(plan)
        changed["root_causes"][0]["calls"][0] = True if damage == "bool" else 1.0
        assert changed == plan
        _answer(first, changed)
    else:
        if damage in ("plan", "both"):
            plan["actions"][0]["deployment"] = "cartservice"
        if damage in ("executed", "both"):
            first["actions"][0]["action"]["deployment"] = "cartservice"
    _reject(repaired)


@pytest.mark.parametrize(
    "damage",
    [
        "revision",
        "missing_revision",
        "missing_digest",
        "missing_answer",
        "answer_type",
        "plan_type",
        "wrong_ordinal",
        "bool_ordinal",
        "missing_ordinal",
        "missing_plan_error",
    ],
)
def test_no_partial_downgrade_or_missing_round_identity(repaired, damage):
    rnd = repaired["rounds"][0]
    if damage == "revision":
        repaired["plan_revision"] = "unknown"
    elif damage == "missing_revision":
        del repaired["plan_revision"]
    elif damage == "missing_digest":
        del rnd["answer_sha256"]
    elif damage == "missing_answer":
        del rnd["answer"]
    elif damage == "answer_type":
        rnd["answer"] = {"actions": []}
    elif damage == "plan_type":
        rnd["plan"] = ["unexpected"]
    elif damage == "missing_plan_error":
        del rnd["plan_error"]
    elif damage == "missing_ordinal":
        del rnd["round"]
    else:
        rnd["round"] = True if damage == "bool_ordinal" else 2
    _reject(repaired)


def test_nested_types_also_bind_the_executed_action(repaired):
    first = repaired["rounds"][0]
    plan = first["plan"]
    planned = plan["actions"][0]
    planned["metadata"] = {"values": [1]}
    actual = first["actions"][0]["action"]
    actual.update(deepcopy(planned))
    _answer(first, plan)
    assert _material(repaired, "C") and repair_routes.review(repaired)
    actual["metadata"]["values"][0] = True
    assert actual == planned
    _reject(repaired)


@pytest.mark.parametrize("mode", ["B", "D"])
def test_first_round_views_bind_what_they_show_but_never_consult_a_later_round(repaired, mode):
    baseline_text = _material(repaired, mode)
    first, second = repaired["rounds"]
    action = first["actions"][0]["action"]
    target = action["deployment"]
    action["deployment"] = "cartservice"
    assert _material(repaired, mode) == baseline_text
    action["deployment"] = target
    second_text = second["answer"]
    second["answer"] = "private later answer"
    assert _material(repaired, mode) == baseline_text
    _reject(repaired)
    second["answer"] = second_text
    first_text = first["answer"]
    first["answer"] = " " + first_text
    with pytest.raises(ValueError):
        _material(repaired, mode)
    first["answer"] = first_text
    first["plan"]["explanation"] = "fabricated"
    with pytest.raises(ValueError):
        _material(repaired, mode)


@pytest.mark.parametrize("keep_cap", [True, False])
def test_pre_digest_loop_still_reparses_explicit_plan_error_records(repaired, keep_cap):
    del repaired["plan_revision"]
    if not keep_cap:
        del repaired["max_rounds"]
    for rnd in repaired["rounds"]:
        del rnd["answer_sha256"]
        assert rnd["plan_error"] == ""
    assert repair_routes.review(repaired) and _material(repaired, "C")
    repaired["rounds"][1]["answer"] = '{"actions":[]}'
    _reject(repaired)


def test_manually_assembled_pre_binding_trial_stays_readable(monkeypatch):
    data = record(monkeypatch, window(80), window(10), targets=("frontend",), outcome="rounds_exhausted")
    data["scenario"] = "SYN"
    assert "max_rounds" not in data and "plan_error" not in data["rounds"][0]
    assert _material(data, "C") and repair_routes.review(data)["outcome"] == "rounds_exhausted"
