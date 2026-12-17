"""Separate actual fresh reads from possible errors if a missing peer were reused."""

import json
from collections import Counter
from itertools import product

import pytest

from scripts import decision_port_repeat as lab
from triage import tool_evidence


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("omitted", [(), ("service",), ("slice",), ("service", "slice")])
def test_later_pair_independent_of_either_arm_or_port_values(wrapped, omitted):
    service = "shippingservice"
    expected = lab.study._batch(service, wrapped, True, target=service)
    later = lab._batch(service, wrapped, omitted)
    assert len(later["tool_calls"]) == 2
    for first, second in zip(expected["tool_calls"], later["tool_calls"], strict=True):
        name = first["function"]["name"]
        assert second["function"]["name"] == name
        key = first["id"]
        assert second["id"] == "later-" + key
        a, b = (json.loads(req["function"]["arguments"]) for req in (first, second))
        assert tool_evidence.parameters_match(name, a, b)
        assert (a != b) == (key in omitted)
        assert b == ({k: v for k, v in a.items() if v is not None} if key in omitted else a)


@pytest.mark.parametrize(
    "early,late,fresh", list(product(lab._WORLDS, lab._WORLDS, product((False, True), repeat=2)))
)
def test_count_only_wrong_agreement_as_a_wrong_state(early, late, fresh):
    score = lab._score(early, late, fresh)
    changes = [a != b and not seen for a, b, seen in zip(early, late, fresh, strict=True)]
    # With two binary port deltas a double change restores the match status.
    assert score["wrong_state_if_reused"] == sum(changes) % 2
    assert score["stale_value_if_reused"] == int(any(changes))
    assert score["false_match_if_reused"] + score["false_difference_if_reused"] == sum(changes) % 2
    if score["false_match_if_reused"]:
        assert late[0] != late[1]
    if score["false_difference_if_reused"]:
        assert late[0] == late[1]
    assert score["backend_reads"] == 3 + sum(fresh)
    assert score["both_fresh"] + score["one_fresh"] + score["neither_fresh"] == 1


@pytest.mark.parametrize("fresh", list(product((False, True), repeat=2)))
def test_all_transition_counts_per_return_order(fresh):
    totals = Counter()
    for a, b in product(lab._WORLDS, repeat=2):
        totals.update(lab._score(a, b, fresh))
    assert totals["cases"] == 16
    assert totals["stale_value_if_reused"] == {0: 12, 1: 8, 2: 0}[sum(fresh)]
    for key in ("false_match_if_reused", "false_difference_if_reused"):
        assert totals[key] == (0 if all(fresh) else 4)


@pytest.mark.parametrize("world", lab._WORLDS)
@pytest.mark.parametrize(
    "bad",
    [
        "turn",
        "state",
        "different_rows",
        "matched_rows",
        "ready_addressed_rows",
        "mapping_differs",
        "selector_differs",
        "visible_from",
    ],
)
def test_comparison_must_be_from_the_specified_time_with_observed_mapping(world, bad):
    same = world[0] == world[1]
    note = {
        "turn": 3,
        "visible_from": 4,
        "state": "matched" if same else "different",
        "selector_differs": False,
        "mapping_differs": bool(world[0]),
        "ready_addressed_rows": 1,
        "matched_rows": int(same),
        "different_rows": int(not same),
    }
    lab._check_comparison(note, world, 3)
    value = note[bad]
    note[bad] = (int(value) if isinstance(value, bool) else bool(value)) if value in (0, 1) else "invalid"
    with pytest.raises(ValueError):
        lab._check_comparison(note, world, 3)
