"""Archive-order controls for the issued clock lookup. Only handmade messages."""

from __future__ import annotations

import pytest
from test_drift_clock_checks import _PAID, _PAY, _SHIP, _SHIPPED, _case, _log
from test_route_counts import create

from scripts import drift_clock_replay as replay
from triage import decision_clocks


def _reference():
    first = _log(_PAY, [("001", _PAID)])
    second = _log(_SHIP, [("003", _SHIPPED)])
    third = _log(_SHIP, [("003", _SHIPPED), ("003", _SHIPPED)])
    h = _case(first, second, third)
    archive = create(first, second, third)["tool_calls"][::-1]
    return decision_clocks._review(h), replay._offline(h, archive)


def test_archived_repeats_are_translated_before_tie_breaking():
    note, reference = _reference()
    expected = reference[0][0][0]["matches"]
    assert [(m["issued"], m["line"]) for m in expected] == [(2, 1), (3, 2)]
    totals = replay._verify(note, reference)
    assert totals["same_times"] == totals["priority_same"] == 1
    assert totals["matches"] == 2 and totals["near"] == 1


@pytest.mark.parametrize("key", ["issued", "line", "kind", "service", "visible_from", "delta_ns"])
def test_equal_counts_do_not_hide_wrong_locations(key):
    note, reference = _reference()
    witness = note["citations"][0]["matches"][0]
    witness[key] = "different" if isinstance(witness[key], str) else witness[key] + 1
    with pytest.raises(ValueError):
        replay._verify(note, reference)


def test_changed_body_is_detected_even_if_both_readers_agreed_on_positions():
    note, reference = _reference()
    reference[1][2][2][1] = reference[1][1][2][1]
    with pytest.raises(ValueError):
        replay._verify(note, reference)


def test_omitted_candidate_is_counted_and_not_replaced():
    note, reference = _reference()
    row = note["citations"][0]
    row["matches"].pop()
    row["count"] -= 1
    result = replay._verify(note, reference)
    assert result["missing_matches"] == 1 and result["same_times"] == result["priority_same"] == 0
    row["matches"][0]["issued"] = 3
    with pytest.raises(ValueError):
        replay._verify(note, reference)
