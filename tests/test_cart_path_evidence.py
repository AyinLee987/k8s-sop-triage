"""Independent three-read controls. A missing observation is never a negative response."""

from copy import deepcopy
from itertools import permutations

import pytest

from triage.cart_path_evidence import review

CASES = [
    ("empty_update_rejected", (("dialed", False), ("resolver_ack", "rejected"), ("addresses", 0))),
    ("nonempty_update_rejected", (("dialed", False), ("resolver_ack", "rejected"), ("addresses", 3))),
    ("dial_without_admission", (("dialed", True), ("method_status", "none"), ("admitted", False))),
    ("admission_without_method", (("dialed", True), ("method_status", "none"), ("admitted", True))),
    ("method_ok_without_units", (("dialed", True), ("method_status", "OK"), ("units", 0))),
    ("method_ok_with_units", (("dialed", True), ("method_status", "OK"), ("units", 7))),
    ("method_error_without_units", (("dialed", True), ("method_status", "Unavailable"), ("units", 0))),
    ("method_error_with_units", (("dialed", True), ("method_status", "Unavailable"), ("units", 1))),
]


def checked(history):
    original = deepcopy(history)
    result = review(history)
    assert history == original
    assert isinstance(result, dict)
    assert result["status"] in {"continue", "observed", "unknown", "conflict"}
    assert type(result["calls_left"]) is int and result["calls_left"] == 3 - len(history)
    units = None if result["status"] == "conflict" else dict(history).get("units")
    assert type(result["units_observed"]) is type(units) and result["units_observed"] == units
    if result["status"] != "observed":
        assert result["finding"] is None
    if result["status"] != "continue":
        assert result["next"] is None
    return result


@pytest.mark.parametrize("finding,steps", CASES)
def test_plan_follows_only_observed_branch_and_requires_all_three_reads(finding, steps):
    history = []
    for operation, value in steps:
        pending = checked(history)
        assert pending["status"] == "continue" and pending["next"] == operation
        history.append((operation, value))
    final = checked(history)
    assert final["status"] == "observed" and final["finding"] == finding
    for order in permutations(steps):
        assert checked(order) == final


@pytest.mark.parametrize("finding,steps", CASES)
def test_delete_any_evidence_or_replace_it_with_a_missing_read(finding, steps):
    for index, (operation, _) in enumerate(steps):
        remainder = steps[:index] + steps[index + 1 :]
        for order in permutations(remainder):
            pending = checked(order)
            assert pending["status"] == "continue" and pending["next"] == operation
            assert checked(order + (steps[index],))["finding"] == finding
        for order in permutations((*remainder, (operation, None))):
            assert checked(order)["status"] == "unknown"


@pytest.mark.parametrize(
    "op", ["dialed", "resolver_ack", "addresses", "admitted", "handled", "method_status", "units"]
)
def test_missing_read_immediately_spends_budget_without_suggesting_a_retry(op):
    result = checked([(op, None)])
    assert result["status"] == "unknown" and result["calls_left"] == 2


@pytest.mark.parametrize("finding,steps", CASES)
def test_unordered_json_pairs_still_need_the_dial_observation(finding, steps):
    first, second, last = map(list, steps)
    history = [last]
    assert checked(history)["next"] == "dialed"
    history.extend([second, first])
    assert checked(history)["finding"] == finding


@pytest.mark.parametrize(
    "history",
    [
        (("dialed", True), ("admitted", True), ("handled", True)),
        (("dialed", True), ("handled", True), ("units", 2)),
        (("dialed", True), ("method_status", "Unavailable"), ("handled", True)),
        (("dialed", False), ("resolver_ack", "accepted"), ("addresses", 1)),
        (("dialed", False), ("resolver_ack", "none"), ("addresses", 0)),
        (("dialed", True), ("handled", False), ("units", 0)),
        (("dialed", None), ("handled", None), ("units", None)),
    ],
)
def test_spent_budget_cannot_substitute_other_facts_for_an_unread_field(history):
    for order in permutations(history):
        assert checked(order)["status"] == "unknown"


@pytest.mark.parametrize(
    "history",
    [
        (("dialed", False), ("admitted", True)),
        (("dialed", False), ("method_status", "OK")),
        (("dialed", False), ("units", 1)),
        (("admitted", False), ("handled", True)),
        (("admitted", False), ("method_status", "Unavailable")),
        (("admitted", False), ("units", 2)),
        (("handled", True), ("method_status", "none")),
        (("handled", False), ("method_status", "Unavailable")),
        (("handled", False), ("units", 1)),
        (("method_status", "none"), ("units", 2)),
        (("dialed", False), ("admitted", True), ("units", 0)),
        (("admitted", False), ("handled", True), ("resolver_ack", None)),
        (("method_status", "none"), ("dialed", True), ("units", 3)),
    ],
)
def test_conflicts_take_precedence_and_withhold_even_measured_units(history):
    for order in permutations(history):
        assert checked(order)["status"] == "conflict"


@pytest.mark.parametrize("op", ["dialed", "admitted", "handled"])
@pytest.mark.parametrize("value", [0, 1, 0.0, "false", "True", [], {}])
def test_boolean_readings_are_not_coerced(op, value):
    with pytest.raises(ValueError):
        review([(op, value)])


@pytest.mark.parametrize("op", ["units", "addresses"])
@pytest.mark.parametrize("value", [True, False, -1, 0.0, 1.5, "0", [], {}])
def test_counts_are_strict_nonnegative_integers(op, value):
    with pytest.raises(ValueError):
        review([(op, value)])


@pytest.mark.parametrize(
    "op,value",
    [
        ("resolver_ack", "OK"),
        ("resolver_ack", "Rejected"),
        ("resolver_ack", "rejected "),
        ("resolver_ack", False),
        ("resolver_ack", {}),
        ("method_status", "accepted"),
        ("method_status", "ok"),
        ("method_status", "unavailable"),
        ("method_status", "None"),
        ("method_status", 0),
        ("method_status", []),
    ],
)
def test_status_vocabularies_cannot_be_mixed_or_normalized(op, value):
    with pytest.raises(ValueError):
        review([(op, value)])


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        "",
        {},
        {"dialed": True},
        ("dialed", True),
        [None],
        ["dialed"],
        [{"op": "dialed", "value": True}],
        [()],
        [("dialed",)],
        [("dialed", True, 0)],
        [("case", "success")],
        [("dialed ", True)],
        [(None, True)],
        [([], False)],
        [("dialed", True), ("dialed", True)],
        [("admitted", True), ("admitted", False)],
        [("units", None), ("dialed", True), ("units", 1)],
        [("units", None), ("units", None)],
        [("dialed", True), ("method_status", "OK"), ("units", 2), ("handled", True)],
        [("dialed", None), ("method_status", None), ("units", None), ("handled", None)],
    ],
)
def test_reject_malformed_duplicate_or_over_budget_inputs(invalid):
    with pytest.raises(ValueError):
        review(invalid)
