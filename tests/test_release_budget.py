"""R353 synthetic cases. Each unit of budget reviews one service."""

import json
from copy import deepcopy

import pytest

from scripts.release_budget import compare


def release(created, drop=False, active=True):
    return {"created": created, "drop": drop, "active": active}


def test_partial_tie_is_split_without_using_labels_or_service_order():
    services = {
        "late": release(30),
        "d": release(20),
        "c": release(20, True),
        "b": release(20, True),
        "early": release(5, True),
        "inactive": release(45, active=False),
    }
    cases = {"X": services}
    truth = {"X": {"c": "cpu", "early": "cpu", "b": "network"}}
    saved = deepcopy(cases)
    out = compare(cases, truth)
    assert saved == cases and json.loads(json.dumps(out)) == out
    assert compare({"X": dict(reversed(services.items()))}, truth) == out
    all_drops = out["all"]
    row = all_drops["cases"]["X"]
    assert row["services"] == ["b", "c", "early"]
    assert row["cpu_services"] == ["c", "early"] and row["other_services"] == ["b"]
    latest = row["latest"]
    assert latest["certain"] == ["late"] and latest["tied"] == ["b", "c", "d"]
    assert latest["slots"] == 2 and latest["probability"]["d"] == pytest.approx(2 / 3)
    assert sum(latest["probability"].values()) == pytest.approx(3)
    assert latest["cpu"] == pytest.approx(2 / 3) and latest["other"] == pytest.approx(
        7 / 3
    )
    assert all_drops["better"]
    assert out["unique"]["selected"] == 0 and not out["unique"]["better"]
    assert out["unique"]["latest"] == {"cpu": 0, "other": 0}


def test_aggregate_compares_totals_and_counts_non_cpu_targets_as_extra_checks():
    cases = {
        "gain": {"a": release(3, True), "b": release(4)},
        "loss": {"a": release(6), "b": release(5, True)},
        "neutral": {"n": release(2, True), "inactive": release(None, active=False)},
    }
    truth = {"gain": {"a": "cpu"}, "loss": {"a": "cpu"}, "neutral": {"n": "network"}}
    out = compare(cases, truth)
    assert out["all"] == out["unique"]
    result = out["unique"]
    assert result["comparable"] and not result["better"]
    assert result["selected"] == 3 and result["cpu"] == 1 and result["other"] == 2
    assert result["latest"] == {"cpu": 1, "other": 2}
    assert result["cases"]["neutral"]["active"] == ["n"]


def test_missing_active_clock_keeps_counts_but_prevents_advantage():
    cases = {
        "good": {"a": release(1, True), "b": release(2)},
        "unknown": {"a": release(1, True), "b": release(None)},
    }
    result = compare(cases, {k: {"a": "cpu"} for k in cases})["all"]
    assert result["cpu"] == 2 and result["missing"] == ["unknown"]
    assert result["cases"]["unknown"]["missing"] == ["b"]
    assert result["cases"]["unknown"]["latest"] is result["latest"] is None
    assert not result["better"] and not result["comparable"]
    assert result["subset"] == {
        "n": 1,
        "selected": 1,
        "cpu": 1,
        "other": 0,
        "latest": {"cpu": 0, "other": 1},
    }


def test_exact_equal_fractional_totals_must_not_trigger():
    cases = {str(i): {s: release(0, s == "a") for s in "abcdefghij"} for i in range(10)}
    truth = {k: {"a" if k == "0" else "b": "cpu"} for k in cases}
    result = compare(cases, truth)["unique"]
    assert result["cpu"] == result["latest"]["cpu"] == 1
    assert not result["better"]


def test_no_available_services():
    result = compare({"q": {}}, {"q": {"a": "cpu"}})["all"]
    assert result["cases"]["q"]["latest"]["probability"] == {}
    assert result["selected"] == 0 and not result["better"]


@pytest.mark.parametrize(
    "invalid", [release(True), release(3, True, False), release(1, 1)]
)
def test_invalid_candidate_or_misaligned_labels_rejected(invalid):
    with pytest.raises(ValueError):
        compare({"q": {"s": invalid}}, {"q": {"s": "cpu"}})
    with pytest.raises(ValueError):
        compare({"q": {}}, {})
