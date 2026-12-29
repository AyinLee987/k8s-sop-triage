"""Synthetic checkout signals and intervened routes only."""

import json
from copy import deepcopy

import pytest

from scripts import checkout_probe_choice as choice
from scripts.catalog_live_probe import compare


def interval(slow=1, n=5):
    start = {
        "namespace": "copy",
        "pod": "probe",
        "container": "server",
        "uid": "owner",
        "epoch": "1",
        "count": 10,
        "le": 10,
        "inf": 10,
        "total": 1,
        "success": 10,
        "failed": None,
        "unknown": None,
    }
    end = {
        **start,
        "count": 10 + n,
        "le": 10 + n - slow,
        "inf": 10 + n,
        "success": 10 + n,
        "total": 1 + (n + slow) / 10,
    }
    return compare(start, end)


def business(slow):
    return [100_000_000] * (12 - slow) + [100_000_001] * slow


def route(slow=12, delayed=""):
    probes = {key: interval(4 if key in delayed else 1) for key in "DTPXQ"}
    return choice.judge(business(slow), probes)


@pytest.fixture
def windows():
    return [
        {
            "stage": i,
            "delay": None if i == 1 else key,
            "A": route(2 if key == "-" else 10, key),
            "B": route(12, "" if key == "D" else key),
        }
        for i, key in enumerate("-DTPXQ-QXPTD-", 1)
    ]


@pytest.mark.parametrize(
    "slow,expected",
    [(2, "fast"), (3, "undetermined"), (9, "undetermined"), (10, "slow")],
)
def test_business_thresholds_and_success_only_abstention(slow, expected):
    d = route(slow, "P")
    assert d["business"] == expected and d["slow"] == slow
    assert d["success"] is None
    assert d["four"] == d["five"] == ("P" if slow == 10 else None)
    assert route(6)["median_ms"] == 100.0000005


@pytest.mark.parametrize(
    ("signals", "four", "five"),
    [("", None, None), ("T", None, "T"), ("DQ", None, None), ("XT", "X", None)],
)
def test_policies_see_only_their_own_candidates(signals, four, five):
    d = route(delayed=signals)
    assert d["four"] == four and d["five"] == five


def test_one_slow_candidate_requires_every_other_candidate_to_be_fast():
    p = route(delayed="X")["probes"]
    p["T"] = interval(2)
    d = choice.judge(business(10), p)
    assert d["four"] == "X" and d["five"] is None
    p["Q"] = interval(2)
    assert choice.judge(business(10), p)["four"] is None


@pytest.mark.parametrize(
    "bad",
    [
        {"valid": False},
        {"valid": 1},
        {"success": 6},
        {"failed": 1},
        {"unknown": 1},
        {"reason": "failed"},
        {"inf": 6},
        {"count": 4},
        {"le": 3},
        {"slow": True},
        {"slow": 2},
        {"decision": "slow"},
        {"total": float("nan")},
        {"total": 0.01},
        {**interval(0, 3), "valid": True, "decision": "fast", "reason": ""},
    ],
)
def test_reject_invalid_or_internally_inconsistent_probe_even_outside_four(bad):
    p = route()["probes"]
    p["T"].update(bad)
    with pytest.raises(ValueError):
        choice.judge(business(0), p)


@pytest.mark.parametrize(
    "bad", [None, [0] * 11, [0] * 13, [False] * 12, [1.0] * 12, [-1] * 12]
)
def test_exactly_twelve_nonnegative_nanosecond_intervals(bad):
    with pytest.raises(ValueError):
        choice.judge(bad, route()["probes"])


def test_missing_and_foreign_candidates_are_not_treated_as_fast():
    p = route()["probes"]
    del p["Q"]
    with pytest.raises(ValueError):
        choice.judge(business(12), p)
    p["D2"] = interval()
    with pytest.raises(ValueError):
        choice.judge(business(12), p)


def test_all_windows_and_distinct_physical_probes(windows):
    before = deepcopy(windows)
    result = choice.summarize(windows)
    assert windows == before
    assert choice.summarize(json.loads(json.dumps(windows))) == result
    assert result["passed"] and result["slow_windows"] == {"A": 10, "B": 13}
    assert result["probe_count"] == 13 * 6 * 5
    assert result["probe_slow"] == 13 * 6 + 10 * 3
    assert result["success"]["unselected"] == 26
    assert (
        result["four"]["original_correct"] == result["five"]["original_correct"] == 14
    )
    assert result["cart_added"] == result["five"]["cart_correct"] == 4
    assert result["four"]["cart_correct"] == 0
    assert [r["stage"] for r in result["controls"]] == [1, 7, 13]
    for policy, a, b in [("success", 0, 0), ("four", 8, 6), ("five", 10, 8)]:
        score = result[policy]
        assert score["wrong"] == 0 and score["correct"] == a + b
        assert score["unselected"] == 26 - a - b
        assert score["missed"] == 18 - a - b
        assert score["by_route"]["A"]["correct"] == a
        assert score["by_route"]["B"]["correct"] == b


@pytest.mark.parametrize("index", [0, 1, 11, 12])
def test_catalog_a_is_never_a_valid_choice_on_b(windows, index):
    windows[index]["B"] = route(12, "D")
    result = choice.summarize(windows)
    assert not result["passed"]
    for key in ("four", "five"):
        assert result[key]["correct"] == (14 if key == "four" else 18)
        assert result[key]["wrong"] == result[key]["by_route"]["B"]["wrong"] == 1


def test_cart_gain_and_preserving_the_original_choices_are_both_required(windows):
    windows[2]["A"] = windows[2]["B"] = route()
    result = choice.summarize(windows)
    assert not result["passed"] and result["cart_added"] == 2
    assert result["four"]["correct"] == 14
    windows[3]["A"] = windows[3]["B"] = route(delayed="PT")
    result = choice.summarize(windows)
    assert result["five"]["original_correct"] == 12
    assert result["four"]["correct"] == 14


def test_all_fast_probes_do_not_prove_business_recovery(windows):
    windows[6]["B"] = route(2)
    result = choice.summarize(windows)
    assert not result["passed"] and result["slow_windows"]["B"] == 12
    assert result["five"]["correct"] == 18 and result["five"]["wrong"] == 0


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows.pop(),
        lambda rows: rows[0].update(stage=True),
        lambda rows: rows[1].update(delay="P"),
        lambda rows: rows[3].pop("B"),
        lambda rows: rows[2]["A"].update(four="T"),
        lambda rows: rows[2]["A"].update(slow=0),
        lambda rows: rows[2]["A"].update(median_ms=100),
        lambda rows: rows[3]["B"]["probes"].update(T=interval(0)),
    ],
)
def test_invalid_schedule_tampered_decision_and_divergent_shared_readings(
    windows, change
):
    change(windows)
    with pytest.raises(ValueError):
        choice.summarize(windows)
