"""R336 checks with synthetic service counts and case labels."""

from copy import deepcopy

import pytest

from scripts.status_rank import compare, rank


def window(n, errors=0, leaf=0, **variants):
    return {
        "main": [n, errors, leaf],
        "known": [n, errors, leaf],
        "no_unknown": [n, errors, leaf],
        "has_child": [n, errors, leaf],
        "ignored": True,
        **variants,
    }


def test_counts_and_rates_measure_different_changes():
    services = {
        "traffic": [window(100), window(200)],
        "missing": [window(100, known=[95, 0, 0]), window(110, known=[40, 0, 0])],
        "large": [window(100, 30), window(100, 31)],
        "jump": [window(100), window(100, 8, 2)],
        "rate": [window(30), window(30, 7)],
        "leaf": [window(30, 2), window(30, 6, 6)],
    }
    saved = deepcopy(services)
    pair = {"E": "rate", "F": "leaf"}
    assert rank(services) == {
        "volume": "traffic",
        "miss": "missing",
        "errors": "large",
        "growth": "jump",
        "main": pair,
        "known": pair,
        "no_unknown": pair,
        "has_child": pair,
    }
    assert services == saved


def test_scopes_apply_own_denominator_and_sample_floor():
    services = {
        "blue": [
            window(100, known=[50, 0, 0], no_unknown=[29, 0, 0], has_child=[50, 0, 0]),
            window(
                100,
                15,
                12,
                known=[50, 15, 12],
                no_unknown=[30, 15, 12],
                has_child=[29, 15, 12],
            ),
        ],
        "red": [window(30), window(30, 6, 6)],
    }
    result = rank(services)
    assert result["known"] == {"E": "blue", "F": "blue"}
    for scope in ("main", "no_unknown", "has_child"):
        assert result[scope] == {"E": "red", "F": "red"}


def test_main_count_floor_and_missing_change_use_both_windows():
    result = rank(
        {
            "no_before": [window(29), window(300, 80, 80, known=[90, 80, 80])],
            "no_after": [window(30), window(29, 29, 29)],
            "fewer_missing": [
                window(100, known=[30, 0, 0]),
                window(100, known=[31, 0, 0]),
            ],
            "more_missing": [window(30), window(30, 1, 1, known=[29, 1, 1])],
        }
    )
    assert result["volume"] is None
    assert result["miss"] == result["growth"] == result["errors"] == "more_missing"
    assert result["known"] == {"E": None, "F": None}


def test_equal_positive_fractions_are_ties_even_if_floats_would_differ():
    result = rank(
        {
            "one": [window(30), window(30, 3, 3)],
            "two": [window(30, 6, 6), window(30, 9, 9)],
        }
    )
    assert result["main"] == {"E": None, "F": None}
    assert result["growth"] is None
    assert result["errors"] == "two"


def test_no_winner_for_empty_and_nonpositive_scores():
    for services in ({}, {"x": [window(60, 4, 3), window(30)]}):
        result = rank(services)
        for key in ("volume", "miss", "errors", "growth"):
            assert result[key] is None
        assert result["main"] == {"E": None, "F": None}


def test_compare_separates_abstentions_and_matches_denominators():
    truth = dict(zip("abcde", "vwxyz", strict=True))
    base = dict(zip("abcde", ["other", "w", None, "y", None], strict=True))
    candidate = dict(zip("abcde", ["v", "other", "x", None, None], strict=True))
    assert compare(base, candidate, truth) == {
        "all": {"n": 5, "E": 2, "F": 2},
        "both": {"n": 2, "E": 1, "F": 1},
        "answered": {"E": 3, "F": 3},
        "fixed": ["a"],
        "broken": ["b"],
        "resolved": ["c"],
        "dropped": ["d"],
        "net": 0,
        "services": ["v", "x"],
        "passed": False,
    }


def test_two_different_gained_services_and_zero_losses_required():
    truth = {"q1": "a", "q2": "a", "q3": "b", "q4": "c"}
    base = {"q1": "x", "q2": "x", "q3": None, "q4": "c"}
    assert compare(base, truth, truth)["passed"]
    assert not compare(base, {**truth, "q3": None}, truth)["passed"]
    for lost in (None, "wrong"):
        result = compare(base, {**truth, "q4": lost}, truth)
        assert result["net"] == 2 and not result["passed"]


def test_invalid_counts_or_unpaired_tickets_rejected():
    with pytest.raises(ValueError):
        rank({"x": [window(30), window(31, 2, 3)]})
    with pytest.raises(ValueError):
        compare({"a": None}, {}, {"a": "x"})
