"""Blind evidence alignment, swapped aliases and paired trial decisions."""

from copy import deepcopy

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414
from test_checkout_resource_outcomes import examples as examples  # noqa: PLC0414
from test_checkout_resource_replay import observations as observations  # noqa: PLC0414

from scripts import checkout_resource_votes as votes

h = votes.h
task = votes.task


@pytest.fixture
def trial(examples):
    entries, reports = examples
    for k, record in reports.items():
        record["proof"]["events"] = h.digest(k)
    packet = task.review(entries, reports)
    ballot = {k: ["G", "交接", []] for k in reports}
    return {
        "records": reports,
        "votes": {
            "prefix": h.digest(packet),
            "readers": [deepcopy(ballot), deepcopy(ballot)],
            "final": ballot,
            "why": {},
        },
    }


def test_no_assumption_from_action_to_report(trial, observations):
    r = votes.analyze(trial, observations)
    assert r["passed"] and len(r["checkout_gains"]) == 4
    assert all(
        v["hits"] == 0 and v["control_G"] == 3 for v in r["plans"]["by_cell"].values()
    )
    assert r["usage"]["verified"] == 44 and not r["votes"]["pick_diff"]


def key(stage, order, arm):
    return next(k for k, a in task.design().items() if a[:3] == (stage, order, arm))


def test_reversed_lane_and_conservative_gate(trial, observations):
    s = trial["votes"]
    i = key(2, "BA", "C")
    decision = ["M", "交接", [["x", "A", "交接", "摘录仅作测试"]]]
    s["readers"][0][i] = decision
    s["final"][i] = deepcopy(decision)
    with pytest.raises(ValueError):
        votes.analyze(trial, observations)
    s["why"][i] = "模拟分歧"
    r = votes.analyze(trial, observations)
    assert r["votes"]["pick_diff"] == r["votes"]["risk_diff"] == [i]
    assert not r["passed"] and r["plans"]["new"] == [[2, "BA", "x", "B"]]
    assert r["plans"]["by_cell"]["BAC"]["first_and_plan"] == 1
    j = key(2, "BA", "B")
    for v in (s["final"], *s["readers"]):
        v[j] = deepcopy(decision)
    assert votes.analyze(trial, observations)["passed"]


def test_fact_error_and_missing_report(trial, examples, observations):
    i = key(6, "AB", "C")
    s = trial["votes"]
    for v in (s["final"], *s["readers"]):
        v[i][2].append(["f", "G", "交接", "错误示例"])
    r = votes.analyze(trial, observations)
    assert r["passed"] and r["plans"]["new"] == [[6, "AB", "f", "G"]]
    for v in (s["final"], *s["readers"]):
        v.pop(i)
    trial["records"][i]["answer"] = None
    trial["records"][i]["proof"].update(issue="answer")
    s["prefix"] = h.digest(task.review(*examples))
    r = votes.analyze(trial, observations)
    assert not r["passed"] and r["plans"]["missing"] == [[6, "AB"]]


@pytest.mark.parametrize(
    "fault",
    [
        lambda s: s["votes"]["final"]["04"].__setitem__(1, "不是原话"),
        lambda s: s["votes"]["readers"][0]["03"].__setitem__(0, "Y"),
        lambda s: s["votes"]["readers"][1].pop("06"),
        lambda s: s["votes"].update(prefix="wrong"),
        lambda s: s["records"]["04"]["proof"].update(events=h.digest("05")),
        lambda s: s["records"]["04"].update(answer="交接变更"),
    ],
)
def test_evidence_alignment(trial, observations, fault):
    fault(trial)
    with pytest.raises(ValueError):
        votes.analyze(trial, observations)
