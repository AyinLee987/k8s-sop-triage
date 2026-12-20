"""Repair claims are conditional on one precise input and a bounded action set."""

import json
from types import SimpleNamespace

import pytest

from scripts import cart_write_repair_audit as audit
from triage import cart_write_repair as repair

BASE = audit.BASE
PATTERN = audit.PATTERN
GOOD = audit.event()
FAIL = audit.event(500)
READ = audit.event(method="GET")
ARGS = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "filter": "/cart",
    "exclude_filter": None,
    "limit": 1,
    "start_time": audit.pinned._at(500),
    "end_time": audit.pinned._at(1000),
}


def row(text, at=605):
    return SimpleNamespace(content=text, timestamp_ms=BASE + at)


def check(rows, shown, *, start=0, end=1000, removed=0, excluded=0, available=None, **overrides):
    available = len(rows) - removed - excluded if available is None else available
    receipt = ([rows[i] for i in shown], available, False, False, removed, excluded)
    return repair.analyze(rows, {**ARGS, **overrides}, (BASE + start, BASE + end), receipt)


def test_two_different_minimal_plans_disclose_different_side_effects():
    info = check([row(GOOD), row(READ)], [1])
    assert info["state"] == "recoverable" and (info["visible"], info["recognized"]) == (0, 1)
    assert info["plans"] == [
        {"changes": ["fields"], "shown": 1, "other_lost": 1, "other_added": 0},
        {"changes": ["limit120"], "shown": 2, "other_lost": 0, "other_added": 0},
    ]
    assert "http" not in json.dumps(info) and "example" not in json.dumps(info)


def test_no_partial_fix_recovers_the_targets_and_a_decoy_is_not_a_target():
    hidden = [row(FAIL), row(GOOD)]
    info = check(
        hidden,
        [],
        filter="POST /cart",
        exclude_filter="POST",
        removed=2,
        end=0,
        end_time=audit.pinned._at(830),
    )
    assert info["plans"] == [
        {"changes": ["fields", "clear", "outward", "limit120"], "shown": 2, "other_lost": 0, "other_added": 0}
    ]
    decoy = row(json.dumps({"nested": json.loads(GOOD)}))
    info = check([row(GOOD), decoy], [1], filter=PATTERN)
    assert info["recognized"] == 1 and info["visible"] == 0
    assert info["plans"][0]["changes"] == ["limit120"]


def test_widening_may_displace_an_already_visible_target_with_later_noise():
    rows = [row(GOOD), row(FAIL, 1300), row(GOOD, 1800)]
    args = {**ARGS, "end_time": audit.pinned._at(1500)}
    targets, pages = repair._table(rows, args, (BASE, BASE + 1000), ([rows[0]], 1, False, False, 0, 0))
    assert targets == {0, 1} and pages[4] == [2]
    assert repair._summary(targets, pages)["plans"] == [
        {"changes": ["outward", "limit120"], "shown": 3, "other_lost": 0, "other_added": 1}
    ]


def test_none_covered_and_irrecoverable_do_not_all_mean_no_entries():
    for info, state in (
        (check([], []), "unobserved"),
        (check([row(READ)], [0]), "unobserved"),
        (check([row(FAIL)], [0]), "covered"),
        (check([row(GOOD) for _ in range(121)], [120]), "insufficient"),
        (check([row(GOOD), row(GOOD)], [0, 1], limit=None), "covered"),
    ):
        assert info["state"] == state and not info["plans"]


@pytest.mark.parametrize(
    "changes",
    [
        {"filter": "POST.*/cart"},
        {"exclude_filter": "[:"},
        {"pod_name": "frontend-cartservice-x"},
        {"pod_name": "checkoutservice-x"},
        {"start_time": "-60"},
        {"start": 10},
        {"available": 2},
        {"limit": True},
        {"removed": 1},
    ],
)
def test_bad_or_opaque_inputs(changes):
    with pytest.raises(ValueError):
        check([row(GOOD)], [0], **changes)


def test_same_bytes_do_not_override_wrong_identity_or_order():
    a = row(GOOD)
    for rows in ([a, a], [row(GOOD, 605), row(GOOD, 501)], [a, row(GOOD)]):
        with pytest.raises(ValueError):
            check(rows, [0])
    with pytest.raises(ValueError):
        check([row(GOOD + "\ncut")], [0])


def test_hidden_alternative_can_be_larger_and_success_not_monotone():
    selections = {k: [] for k in range(16)}
    selections.update({1: [0], 6: [0], 7: [0]})
    assert [v["changes"] for v in repair._summary({0}, selections)["plans"]] == [
        ["fields"],
        ["clear", "outward"],
    ]
