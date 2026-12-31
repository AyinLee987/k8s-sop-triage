"""Synthetic switchbacks for R377. No captures or external services required."""

import json
from copy import deepcopy

import pytest

from scripts.cart_switch_score import score

MS = 1_000_000


def _row(add, read=10 * MS, post=100 * MS, get=900 * MS, recommend=600 * MS):
    return {
        "post": post,
        "get": get,
        "elapsed": post + get,
        "add": add,
        "read": read,
        "recommend": recommend,
    }


def _windows():
    return [
        {
            "arm": arm,
            "valid": True,
            "rate": 100,
            "rows": [_row((65 if arm == "A" else 40) * MS) for _ in range(24)],
        }
        for arm in "ABBABAAB"
    ]


def test_derive_each_operation_before_taking_window_quantiles():
    windows = _windows()
    windows[0]["rows"] = [
        _row(0, read=0, get=200 * MS, recommend=0),
        _row(20 * MS, read=0, get=400 * MS, recommend=0),
        _row(0, read=20 * MS, get=400 * MS, recommend=200 * MS),
    ] * 8
    windows[1]["rows"] = [_row(i) for i in range(24, 0, -1)]
    original = deepcopy(windows)
    result = score(windows)
    assert windows == original
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    first, second = result["windows"][:2]
    assert first["median_ns"] == {
        "post": 100 * MS,
        "get": 400 * MS,
        "elapsed": 500 * MS,
        "add": 0,
        "read": 0,
        "recommend": 0,
        "cart": 20 * MS,
        "without_recommend": 300 * MS,
    }
    assert first["p95_ns"]["cart"] == 20 * MS
    assert second["median_ns"]["add"] == 12.5
    assert second["p95_ns"]["add"] == 23
    assert result["pairs"][0]["p95_ns"]["add"] == 20 * MS - 23


def test_treatment_always_subtracts_b_and_drift_subtracts_later():
    windows = _windows()
    for i, w in enumerate(windows, 1):
        w["rows"] = [_row(i * MS) for _ in range(24)]
    result = score(windows)
    pairs = result["pairs"]
    assert [p["order"] for p in pairs] == ["AB", "BA", "BA", "AB"]
    assert [p["stages"] for p in pairs] == [[1, 2], [4, 3], [6, 5], [7, 8]]
    assert [p["median_ns"]["cart"] for p in pairs] == [-MS, MS, MS, -MS]
    assert [d["stages"] for d in result["drift"]] == [[2, 3], [6, 7]]
    assert [d["order"] for d in result["drift"]] == ["BB", "AA"]
    assert all(d["p95_ns"]["cart"] == -MS for d in result["drift"])
    assert not result["advance"]


def test_three_gains_exactly_two_hidden_and_no_reverse_qualify():
    windows = _windows()
    windows[0]["rows"] = [_row(65 * MS, post=125 * MS) for _ in range(24)]
    windows[6]["rows"] = [_row(15 * MS + 1) for _ in range(24)]
    result = score(windows)
    assert result["eligible"] and result["advance"]
    assert (result["gains"], result["reversals"], result["hidden"]) == (3, 0, 2)
    assert [p["hidden"] for p in result["pairs"]] == [False, True, True, False]
    windows[6]["rows"] = [_row(15 * MS) for _ in range(24)]
    result = score(windows)
    assert result["reversals"] == 1
    assert not result["advance"]


@pytest.mark.parametrize(
    "post,get",
    [(125, 875), (75, 925), (113, 912)],
)
def test_equal_threshold_in_any_outer_median_prevents_hidden_gain(post, get):
    windows = _windows()
    for i in (0, 3, 5):
        windows[i]["rows"] = [
            _row(65 * MS, post=post * MS, get=get * MS) for _ in range(24)
        ]
    result = score(windows)
    assert result["gains"] == 4
    assert result["hidden"] == 1
    assert not result["advance"]


def test_two_gains_are_insufficient_and_half_a_nanosecond_is_not_rounded_up():
    windows = _windows()
    for i in (0, 3):
        for row in windows[i]["rows"][:12]:
            row["add"] -= 1
    result = score(windows)
    assert result["pairs"][0]["median_ns"]["cart"] == 25 * MS - 0.5
    assert result["gains"] == result["hidden"] == 2
    assert not result["advance"]


def test_rate_cutoff_applies_only_to_treatment_pairs_and_includes_equality():
    windows = _windows()
    windows[2]["rate"], windows[3]["rate"] = 0.07, 0.1
    result = score(windows)
    assert result["pairs"][1]["rate_ratio"] == 0.7
    assert result["drift"][0]["rate_ratio"] < 0.7
    assert result["advance"]
    windows[2]["rate"] = 0.069999
    result = score(windows)
    assert result["gains"] == 3
    assert not result["pairs"][1]["valid"]
    assert not result["eligible"] and not result["advance"]


@pytest.mark.parametrize("valid,n", [(False, 24), (False, 19), (False, 0), (True, 23)])
def test_invalid_or_partial_window_cannot_be_removed_from_the_decision(valid, n):
    windows = _windows()
    windows[5].update(valid=valid, rows=windows[5]["rows"][:n])
    result = score(windows)
    assert len(result["pairs"]) == 4
    assert not result["windows"][5]["valid"]
    assert result["windows"][5]["n"] == n
    assert not result["pairs"][2]["valid"]
    assert not result["drift"][1]["valid"]
    assert not result["eligible"] and not result["advance"]
    if not n:
        assert result["windows"][5]["median_ns"] is None
        assert result["pairs"][2]["p95_ns"] is None


@pytest.mark.parametrize("rate", [0, -1, True, "100", float("nan"), float("inf")])
def test_invalid_rates(rate):
    windows = _windows()
    windows[0]["rate"] = rate
    with pytest.raises(ValueError):
        score(windows)


@pytest.mark.parametrize(
    "patch",
    [{"add": -1}, {"read": True}, {"elapsed": 1}, {"post": 1.5}, {"extra": 0}],
)
def test_invalid_timing_rows(patch):
    windows = _windows()
    windows[0]["rows"][0].update(patch)
    with pytest.raises(ValueError):
        score(windows)


def test_windows_cannot_be_dropped_reordered_or_padded():
    windows = _windows()
    with pytest.raises(ValueError):
        score(windows[:-1])
    with pytest.raises(ValueError):
        score([windows[1], windows[0], *windows[2:]])
    windows[0]["rows"].append(_row(0))
    with pytest.raises(ValueError):
        score(windows)
