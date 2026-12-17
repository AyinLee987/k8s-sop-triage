"""Stopping and pricing must be checked against independent outcome labels."""

from copy import deepcopy
from dataclasses import replace

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_progress_trial as lab

logs = harness.logs


def test_earlier_stopping_saves_requests_but_can_increase_dispatches(logs):
    groups = panels()
    before = deepcopy(groups)
    report = lab.measure(harness.boundary()[0], logs, groups)
    assert groups == before
    assert report["dispatches"] == {"frontend": 270, "probes": 492}
    for scope, expected in {
        "individual": {
            "all": (810, 45, 0),
            "sixteen": (700, 65, 5),
            "eight": (660, 85, 5),
            "four": (612, 158, 13),
            "eight_then_rest": (660, 55, 5),
        },
        "shared": {
            "all": (162, 9, 0),
            "sixteen": (140, 13, 1),
            "eight": (132, 17, 1),
            "four": (132, 34, 1),
            "eight_then_rest": (132, 11, 1),
        },
    }.items():
        stats = report["strategies"][scope]
        for name, (requests, calls, early) in expected.items():
            row = stats[name]
            assert row["confirmed"] == 24 and row["corrected"] == 21
            assert row["available"] == expected["all"][0] == row["saved"] + row["checked"]
            assert (row["checked"], row["probes"], row["stopped_early"]) == (requests, calls, early)
            assert row["bytes"] >= row["max_bytes"] > 0
        assert stats["four"]["bytes"] > stats["all"]["bytes"]
        assert stats["eight_then_rest"]["max_bytes"] < stats["all"]["max_bytes"]
    assert "example-" not in repr(report)


@pytest.mark.parametrize(
    "case", ["extra", "few", "wrong", "state", "swapped", "call", "group", "row", "omit", "claim"]
)
def test_scoring_detects_wrong_or_late_action_even_when_the_verdict_is_true(logs, case):
    group = panels()[-1]
    claims = ("registered",)
    data = lab._freeze(harness.boundary()[0], logs, group, "eight", claims)
    outcomes, positions, sizes = data
    (outcome,) = outcomes
    check = outcome.check
    assert lab._score(group["observations"], claims, data, "eight")["corrected"] == 1
    assert (outcome.checked, outcome.calls) == (8, 1)
    if case == "extra":
        data = lab._freeze(harness.boundary()[0], logs, group, "all", claims)
    if case == "few":
        data = lab._freeze(harness.boundary()[0], logs, group, "four", claims)
    if case == "wrong":
        outcomes[0] = replace(outcome, calls=2)
    if case == "state":
        outcomes[0] = replace(outcome, check=replace(check, state="confirmed"))
    if case == "swapped":
        positions.reverse()
    if case in ("call", "group", "row"):
        location = list(positions[1])
        location[("call", "group", "row").index(case)] += 1
        positions[1] = tuple(location)
    if case == "omit":
        sizes.clear()
    if case == "claim":
        claims = ("entered",)
    with pytest.raises(ValueError):
        lab._score(group["observations"], claims, data, "eight")


@pytest.mark.parametrize("mode", ["all", "four", "eight", "eight_then_rest", "sixteen"])
def test_shared_review_can_resume_after_early_stop_without_repeating_an_old_probe(logs, mode):
    source = panels()
    group = source[-3]
    group["observations"][1] = deepcopy(source[-2]["observations"][-1])
    claims = ("continuous", "registered", "recovery")
    frozen = lab._freeze(harness.boundary()[0], logs, group, mode, claims)
    first, second, third = frozen[0]
    assert first.check.state == "counterexample" and first.checked == min(38, lab._BATCHES[mode])
    assert second.check.state == "confirmed" and second.checked == 38
    assert third.check.state == "counterexample" and third.receipts == second.receipts
    assert first.receipts == second.receipts[: first.calls + 1]
    result = lab._score(group["observations"], claims, frozen, mode)
    assert result["checked"] == 38 and result["corrected"] == 2 and result["confirmed"] == 1
