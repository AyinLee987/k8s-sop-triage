"""Synthetic checks that a structural proposal cannot discard unrelated report context."""

import json
from copy import deepcopy

import pytest
from test_trajectory_review import revise_answer, sidecar_record, two_empty

from scripts.review_worker import validate_trace
from triage.reviewer import candidate, packet, propose
from triage.trajectory import parse_report, review

PRIVATE = "private-review-context"
CASES = [(sidecar_record, "qualify"), (two_empty, "reopen")]


def _task(raw, decision):
    task = packet(review(raw), "ticket")
    trace = task["trace"]
    validate_trace(trace)
    assert PRIVATE not in json.dumps(task)
    assert trace["state"] == "review"
    (finding,) = trace["findings"]
    assert finding["code"] == ("pod_container_scope" if decision == "qualify" else "empty_logs_exclusion")
    edit = {"finding": 0, "decision": decision, "calls": finding["calls"]}
    return task, {"digest": task["digest"], "edits": [edit]}


def _check_only(raw, decision):
    original = deepcopy(raw)
    task, forced = _task(raw, decision)
    assert task["trace"]["findings"][0]["action"] == "check"
    baseline = propose(task)
    assert not baseline["edits"]
    assert candidate(raw, task, baseline)["suggested_answer"] is None
    with pytest.raises(ValueError, match="outside allowed scope"):
        candidate(raw, task, forced)
    assert raw == original


@pytest.mark.parametrize("factory,decision", CASES)
@pytest.mark.parametrize(
    "context",
    [
        {"explanation": PRIVATE},
        {"explanation": "另有逐笔链路证明该服务未被调用。" + PRIVATE},
        {"actions": [{"target": PRIVATE, "operation": "synthetic"}]},
        {"expect": "预计延迟下降一半。" + PRIVATE},
        {"extra_context": {"recommendations": [PRIVATE]}},
    ],
)
def test_context_keeps_the_finding_but_revokes_both_old_and_new_edits(factory, decision, context):
    raw = factory()
    prior, reply = _task(raw, decision)
    assert prior["trace"]["findings"][0]["action"] == decision
    revise_answer(raw, lambda report: report.update(context))
    _check_only(raw, decision)
    with pytest.raises(ValueError, match="trace has changed"):
        candidate(raw, prior, reply)


@pytest.mark.parametrize(
    "extra",
    [
        "此前 PlaceOrder→payment 耗时 370ms 已查明仅为日志错序，实际为 0ms。" + PRIVATE,
        {"status": "resolved", "detail": PRIVATE},
        None,
    ],
)
def test_other_gaps_can_invalidate_a_positive_wait(extra):
    raw = two_empty()
    revise_answer(raw, lambda report: report["unexplained"].append(extra))
    _check_only(raw, "reopen")


@pytest.mark.parametrize(
    "section,other",
    [
        (
            "root_causes",
            {"object": "boutique/Pod/cartservice-other/server", "cause": PRIVATE},
        ),
        (
            "not_causes",
            {"object": "cartservice", "why": "业务没有经过该服务。" + PRIVATE},
        ),
    ],
)
def test_sidecar_qualification_requires_a_unique_service_claim(section, other):
    raw = sidecar_record()
    revise_answer(raw, lambda report: report.setdefault(section, []).append(other))
    _check_only(raw, "qualify")


@pytest.mark.parametrize("factory,decision", CASES)
@pytest.mark.parametrize("context", [{}, {"explanation": "", "actions": [], "expect": ""}])
def test_reconstruction_preserves_empty_and_absent_fields(factory, decision, context):
    raw = factory()
    revise_answer(raw, lambda report: report.update(context))
    original = deepcopy(raw)
    before = parse_report(raw)
    task, reply = _task(raw, decision)
    assert task["trace"]["findings"][0]["action"] == decision
    if decision == "qualify":
        assert "not_causes" not in before
        assert propose(task) == reply
    result = candidate(raw, task, reply)
    assert result["state"] == "proposed" and raw == original
    after = result["suggested_answer"]
    for key in ("explanation", "actions", "expect"):
        assert (key in after, after.get(key)) == (key in before, before.get(key))
    assert after["unexplained"][:-1] == before.get("unexplained", [])
    if decision == "qualify":
        assert "not_causes" not in after
        assert after["root_causes"][1]["mechanism"] == "unknown"
    else:
        assert after["root_causes"] == before["root_causes"]


def test_partial_reopening_keeps_the_remaining_services_original_justification():
    raw = two_empty()
    why = "Pod Ready，日志中没有异常。"
    revise_answer(raw, lambda report: report["not_causes"][0].update(why=why))
    task, reply = _task(raw, "reopen")
    after = candidate(raw, task, reply)["suggested_answer"]
    assert after["not_causes"] == [{"object": "currencyservice", "why": why}]


@pytest.mark.parametrize("extra", ["已有逐容器证据。" + PRIVATE, {"status": "resolved"}, None])
def test_sidecar_claim_cannot_be_softened_in_isolation_from_another_gap(extra):
    raw = sidecar_record()
    revise_answer(raw, lambda report: report.update(unexplained=[extra]))
    _check_only(raw, "qualify")


@pytest.mark.parametrize("role", [None, PRIVATE, {"scope": PRIVATE}])
def test_unrecognized_roles_cannot_be_carried_into_a_replacement(role):
    _check_only(sidecar_record(role=role), "qualify")


def test_independent_sections_are_preserved_exactly_by_a_qualification():
    raw = sidecar_record(role="primary")
    revise_answer(
        raw,
        lambda report: report.update(
            not_causes=[{"object": "frontend", "why": PRIVATE}],
            unexplained=[],
            extension={},
        ),
    )
    task, reply = _task(raw, "qualify")
    before = parse_report(raw)
    after = candidate(raw, task, reply)["suggested_answer"]
    assert after["root_causes"][1]["role"] == "primary"
    assert after["root_causes"][::2] == before["root_causes"][::2]
    assert after["not_causes"] == before["not_causes"]
    assert after["extension"] == {}


def test_joint_reopening_removes_only_the_affected_group():
    from test_trajectory_review import ARGS, log_trace

    shipping = ("no_data", ARGS, "No logs")
    currency = ("no_data", {**ARGS, "pod_name": "currencyservice-y"}, "No logs")
    raw = log_trace([shipping, currency], [currency, shipping])
    other = {"object": "frontend", "why": PRIVATE}
    revise_answer(raw, lambda report: report["not_causes"].insert(0, other))
    task = packet(review(raw), "ticket")
    assert PRIVATE not in json.dumps(task)
    reply = {
        "digest": task["digest"],
        "edits": [
            {"finding": i, "decision": "reopen", "calls": f["calls"]}
            for i, f in enumerate(task["trace"]["findings"])
        ],
    }
    assert len(reply["edits"]) == 2
    after = candidate(raw, task, reply)["suggested_answer"]
    assert after["not_causes"] == [other]
    assert after["unexplained"][:-2] == parse_report(raw)["unexplained"]
    assert all(
        line.startswith(name + " 待核实")
        for name, line in zip(["shippingservice", "currencyservice"], after["unexplained"][-2:], strict=True)
    )
