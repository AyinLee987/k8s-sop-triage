"""Sanity checks for the frozen experiment, independent of detector performance."""

from __future__ import annotations

import hashlib
import json

import drift_benchmark as audit
import drift_cases_actions
import drift_cases_reports
import pytest


def test_frozen_scenarios():
    cases = [*drift_cases_actions.cases(), *drift_cases_reports.cases()]
    digest = hashlib.sha256(json.dumps(cases, sort_keys=True, allow_nan=False).encode()).hexdigest()
    assert digest == "42b97da62359cacce9798cca06fd051c8b1ed1fd2dee6d03afd7bf4ca0fae9a1"
    actual = audit.evaluate(cases)
    assert (actual["positive"], actual["negative"]) == (8, 8)
    for counts in actual["totals"].values():
        assert sum(counts.values()) == 16
        assert not counts["invalid"]
    assert all(
        case["predictions"]["decision"]
        == audit._key([{"turn": t, "issued": i} for t, i, _ in case["detected"]])
        for case in actual["cases"]
    )


def test_complete_ties_and_coordinates():
    expected = [(2, 3), (2, 5)]
    assert audit._score(expected, list(reversed(expected))) == "exact"
    for guess in ([(2, 3)], [(2, 3), (2, 5), (2, 4)], [(2, 3), (1, 5)]):
        assert audit._score(expected, guess) == "other_step"
    assert audit._score(expected, []) == "miss"
    assert audit._score([], expected) == "false_alarm"
    assert audit._score([], []) == "quiet"


def test_reject_false_or_duplicate_reference_before_scoring():
    row = list(drift_cases_actions.cases())[-1]
    name, messages, _, reason = row
    with pytest.raises(ValueError):
        audit.evaluate([row, row])
    for invalid in ([(2, None)], [(1, 3)], [(1, 1), (2, 5)], [(2, 3)] * 2):
        with pytest.raises(ValueError):
            audit.evaluate([(name, messages, [(t, i, "x") for t, i in invalid], reason)])


def test_invalid_does_not_get_credit_as_quiet():
    result = audit.evaluate([("invalid", [], [], "no messages")])
    assert all(dict(counts) == {"invalid": 1} for counts in result["totals"].values())
