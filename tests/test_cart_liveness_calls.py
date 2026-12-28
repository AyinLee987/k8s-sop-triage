"""Synthetic call projections for the three GetCart observation periods."""

import json

import pytest

from scripts.cart_liveness_calls import assess


def calls(before=3, during=183, after=3, wait=180):
    return [
        {
            "i": i,
            "start_ms": i * 2000,
            "elapsed_ms": (before, during, after)[i // 50],
            "ok": True,
            "empty": True,
            "reads": 1,
            "replies": 1,
            "wait_ms": wait if 50 <= i < 100 else 0,
            "extra": 0,
            "links": 1,
        }
        for i in range(150)
    ]


def test_phases_use_fixed_indices_and_report_interference():
    rows = calls()
    rows[60].update(extra=2, links=7, reads=2, replies=2)
    rows[89].update(extra=3, links=7, elapsed_ms=200)
    result = assess(rows[::-1])
    assert result == json.loads(json.dumps(result, allow_nan=False))
    assert result["supported"] is True
    assert result["deltas"] == [180, 180]
    assert result["recovery_delta"] == 0
    assert [p["n"] for p in result["phases"]] == [30, 30, 30]
    assert [p["median"] for p in result["phases"]] == [3, 183, 3]
    phase = result["phases"][1]
    assert phase["range"] == [183, 200]
    assert phase["start_range"] == [120_000, 178_000]
    assert phase["extra"] == 5
    assert phase["connections"] == 2
    assert phase["multiple_reads"] == 1
    assert phase["reads"] == phase["replies"] == 31


@pytest.mark.parametrize("i", [10, 39, 60, 89, 110, 139])
def test_failed_core_calls_stay_in_denominator(i):
    rows = calls()
    rows[i].update(ok=False, empty=False, reads=0, replies=0, links=0, wait_ms=0)
    result = assess(rows)
    phase = result["phases"][i // 50]
    assert result["supported"] is False
    assert phase["n"] == 30
    assert phase["errors"] == phase["unverified"] == 1
    assert phase["nonempty"] == 0
    assert result["outer_errors"] == 0


def test_outer_failures_are_reported_without_replacing_core_calls():
    rows = calls()
    for row in rows:
        if not 10 <= row["i"] % 50 < 40:
            row.update(ok=False, empty=False, reads=0, replies=0, links=0, wait_ms=0)
    result = assess(rows)
    assert result["supported"] is True
    assert result["outer_errors"] == result["outer"]["n"] == 60
    assert result["outer"]["connections"] == 0
    assert result["outer"]["unverified"] == 60


@pytest.mark.parametrize(
    "change",
    [
        {"empty": False},
        {"reads": 0, "replies": 0, "links": 0, "wait_ms": 0},
        {"replies": 0},
        {"reads": 0},
        {"links": 0},
    ],
)
def test_success_without_empty_cart_or_matching_cache_evidence(change):
    rows = calls()
    rows[24].update(change)
    result = assess(rows)
    assert not result["supported"]
    assert result["phases"][0]["errors"] == 0


def test_reply_on_another_call_cannot_repair_missing_evidence():
    rows = calls()
    rows[66]["replies"] = 0
    rows[67]["replies"] = 2
    result = assess(rows)
    assert not result["supported"]
    phase = result["phases"][1]
    assert phase["reads"] == phase["replies"] == 30
    assert phase["unverified"] == 2


@pytest.mark.parametrize(
    ("before", "during", "after", "wait", "supported"),
    [
        (30.1, 180.1, 60.1, 150, True),
        (60.1, 180.1, 30.1, 150, True),
        (30.1, 180.099, 60.1, 150, False),
        (60.1, 180.099, 30.1, 150, False),
        (30, 181, 60.001, 150, False),
        (60.001, 181, 30, 150, False),
        (3, 183, 3, 149.999, False),
    ],
)
def test_all_thresholds_are_inclusive(before, during, after, wait, supported):
    result = assess(calls(before, during, after, wait))
    assert result["supported"] is supported
    assert result["recovery_delta"] == pytest.approx(after - before)


def test_even_sample_medians_not_means_or_selected_side():
    rows = calls()
    for i in range(60, 90):
        rows[i].update(
            wait_ms=140 if i < 75 else 160, elapsed_ms=160 if i < 75 else 200
        )
    rows[89].update(wait_ms=500, elapsed_ms=510)
    result = assess(rows)
    assert result["supported"]
    assert result["phases"][1]["wait_median"] == 150
    assert result["phases"][1]["wait_range"] == [140, 500]
    assert result["phases"][1]["median"] == 180


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ok", 1),
        ("empty", "false"),
        ("i", True),
        ("i", 150),
        ("i", 2),
        ("reads", 1.0),
        ("replies", -1),
        ("links", False),
        ("extra", -3),
        ("start_ms", 4001),
        ("start_ms", 0),
        ("elapsed_ms", float("nan")),
        ("elapsed_ms", None),
        ("wait_ms", float("inf")),
        ("wait_ms", -1),
    ],
)
def test_malformed_value_even_on_outer_call(key, value):
    rows = calls()
    rows[1][key] = value
    with pytest.raises(ValueError):
        assess(rows)


def test_all_scheduled_rows_and_fields_are_required():
    rows = calls()
    with pytest.raises(ValueError):
        assess(rows[:-1])
    del rows[70]["reads"]
    with pytest.raises(ValueError):
        assess(rows)
