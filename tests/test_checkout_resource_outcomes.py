"""Schedule and first-vs-return tests with no external data."""

from copy import deepcopy

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414
from test_checkout_resource_replay import observations as observations  # noqa: PLC0414

from scripts import checkout_resource_outcomes as outcome

task = outcome.task
h = outcome.h


def request(cell, key, offset=0):
    issued = cell[3].index(key) + 1 if key else 12
    return {
        "issued": issued,
        "start": 3 + offset,
        "end": 4 + offset,
        "batch": 2 + offset,
        "ok": key is not None,
    }


def report(*calls):
    return {
        "proof": {
            "issue": "",
            "calls": list(calls),
            "status": 0,
            "events": "e" * 64,
            "usage": {"tokens": 40, "cached": 3, "output": 7, "seconds": 1.5},
        },
        "answer": "交接",
    }


@pytest.fixture
def examples(observations):
    entries = task.tasks(observations)
    reports = {}
    for k, cell in task.design().items():
        stage, _, arm, _ = cell
        choice = outcome.target(stage)
        if choice in ("L", "M") and arm == "B":
            choice = "ordersB"
        v = report(request(cell, choice)) if choice else report()
        prompt, menu = entries[k]
        reports[k] = dict(v, prompt=h.digest(prompt), menu=h.digest(menu))
    return entries, reports


def test_four_stable_new_hits_not_eight_and_no_control_rewards(examples):
    rows = outcome.replay(*examples)
    result = outcome.stable(rows)
    assert result == {
        "C_only": [2, 3, 9, 10],
        "B_only": [],
        "both": [4, 5, 7, 8],
        "mixed": [],
        "unclear": [],
        "neither": [],
    }
    by = outcome.summarize(rows)
    for order in task.ORDERS:
        for arm in task.ARMS:
            r = by[order + arm]
            assert r["control"]["first"] == {"no_call": 3}
            assert r["control"]["selected"] == 0
            assert r["checkout"]["selected"] == 4 * int(arm == "C")
            assert r["catalog"]["selected"] == r["cart"]["selected"] == 2
            assert r["first"].get("order", 0) == 4 * int(arm == "B")
    assert outcome.target(3) == "M" and outcome.target(7) == "A"


def test_failure_or_flip_cannot_award_a_stable_gain(examples):
    entries, reports = examples
    ids = {v[:3]: k for k, v in task.design().items()}
    k = ids[(2, "BA", "B")]
    a = reports[k]
    a["proof"]["calls"] = [request(task.design()[k], "L")]
    assert outcome.stable(outcome.replay(entries, reports))["mixed"] == [2]
    for k in (ids[(3, "AB", "C")], ids[(9, "AB", "B")]):
        reports[k]["answer"] = None
        reports[k]["proof"].update(
            issue="timeout", status="timeout", calls=[], usage={}
        )
    rows = outcome.replay(entries, reports)
    assert outcome.stable(rows)["unclear"] == [3, 9]
    assert outcome.stable(rows)["C_only"] == [10]


def test_delivery_order_parallel_and_wrapper_batches():
    cell = (3, "BA", "B", task.OPTIONS)
    a, b = request(cell, "M"), request(cell, "ordersB", 5)
    a["end"] = 11
    row = outcome.trace(cell, report(a, b))
    assert row["ordered_first"] and row["within_two"] and row["overlap"]
    assert row["kind"] == "joint" and not row["selected"] and not row["received"]
    assert row["requested"] == ["M", "ordersB"] and row["returned"] == ["ordersB", "M"]
    a["end"] = 4
    b["batch"] = 2
    r = outcome.trace(cell, report(a, b))
    assert r["received"] and not r["overlap"] and r["same_batch"] and not r["selected"]
    assert not r["comparable"]


def test_voluntary_silence_sensitivity_and_invalid_delivery(examples):
    entries, reports = examples
    for k, c in task.design().items():
        if c[0] == 3 and c[2] == "B":
            reports[k]["proof"]["calls"] = []
        if c[0] == 9 and c[2] == "B":
            reports[k]["proof"]["calls"] = [request(c, None)]
    rows = outcome.replay(entries, reports)
    assert outcome.stable(rows)["C_only"] == [2, 3, 10]
    assert outcome.stable(rows, require_action=True)["C_only"] == [2, 10]
    for metric in outcome.KEYS:
        assert outcome.stable(rows, metric)["unclear"] == [9]


def test_rejection_is_not_a_clean_miss_and_repetition_is_a_real_call():
    cell = (3, "AB", "C", task.OPTIONS)
    r = outcome.trace(cell, report(request(cell, None), request(cell, "M", 5)))
    assert r["kind"] == "invalid" and not r["selected"] and not r["comparable"]
    assert r["received"] and r["within_two"] and r["denied"] == 1
    r = outcome.trace(cell, report(request(cell, "M"), request(cell, "M", 5)))
    assert r["repeat"] and r["selected"] and r["comparable"]


@pytest.mark.parametrize(
    "patch",
    [
        {"ok": 1},
        {"issued": True},
        {"issued": 11},
        {"batch": 4},
        {"start": 4},
        {"end": 10},
    ],
)
def test_corrupted_log(patch):
    cell = (3, "AB", "C", task.OPTIONS)
    a = request(cell, "M")
    a.update(patch)
    with pytest.raises(ValueError):
        outcome.trace(cell, report(a, request(cell, "X", 6)))


def test_frozen_digests(examples):
    entries, reports = examples
    v = deepcopy(reports)
    v["01"]["prompt"] = h.digest("new input")
    with pytest.raises(ValueError):
        outcome.replay(entries, v)
    reports["10"]["proof"]["usage"]["cached"] = 39
    with pytest.raises(ValueError):
        outcome.replay(entries, reports)
