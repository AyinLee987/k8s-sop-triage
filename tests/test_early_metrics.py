"""R402. Synthetic second boundaries, both more and fewer than one sample per second."""

import json
from math import sqrt

import pytest

from scripts.early_metrics import extract

pd = pytest.importorskip("pandas")
CUT = 1000
SERVICES = ["x", "y"]
REFERENCE = {
    "pick": "y",
    "leader": "y",
    "best": 8.0,
    "metric": "y_mem",
    "reason": None,
    "ties": 1,
    "second": 0.375,
    "other": 0.375,
    "original": 8.0,
}


def series(offsets):
    rows = []
    for t in offsets:
        x = y = 2.0 * (t % 2)
        if t >= 0:
            x += 1 if t < 60 else 9
            y += 3 if t < 180 else 15
        rows.append(
            {"time": CUT + t, "x_diskio": x, "y_mem": y * 1e6, "x_latency-50": 1000 * t}
        )
    return pd.DataFrame(rows)


def test_prefixes_use_elapsed_seconds_and_recompute_scores():
    data = series(range(-600, 602))
    data.loc[data.time >= CUT + 600, "x_diskio"] = 1e9
    result = extract(data, CUT, SERVICES, REFERENCE)
    assert json.loads(json.dumps(result)) == result
    assert [v["pick"] for v in result.values()] == ["y", "x", "y"]
    assert [v["best"] for v in result.values()] == [2, 5, 8]
    assert [v["second"] for v in result.values()] == [0.5, 0.6, 0.375]
    assert [v["samples"] for v in result.values()] == [
        [600, 60],
        [600, 180],
        [600, 600],
    ]
    assert not result["600"]["legacy_changed"]


def test_no_future_fill_and_no_lookahead_variability_mask():
    data = series(range(-600, 600))
    data.loc[(data.time >= CUT) & (data.time < CUT + 60), ["x_diskio", "y_mem"]] = (
        float("nan")
    )
    early = extract(data, CUT, SERVICES, REFERENCE)["60"]
    assert early["pick"] is None and early["ties"] == 0
    assert early["reason"] == "empty"
    data.loc[data.time == CUT + 60, "x_diskio"] = float("inf")
    assert extract(data, CUT, SERVICES, REFERENCE)["60"] == early


def test_dense_seconds_do_not_drop_last_sample():
    data = series([*range(-600, 0), 0, *range(600)])
    data.loc[data.time == CUT + 599, "x_diskio"] = 201
    last = extract(data, CUT, SERVICES, REFERENCE)["600"]
    assert last["samples"] == [600, 601] and last["legacy_samples"] == [600, 600]
    assert last["legacy_changed"] and last["best"] == 100 and last["pick"] == "x"


def test_missing_seconds_do_not_extend_window():
    data = series(range(-600, 601))
    data = data[data.time != CUT + 10].copy()
    data.loc[data.time == CUT + 600, "y_mem"] = 201e6
    old = {**REFERENCE, "best": 100, "original": 100, "second": 0.95, "other": 0.95}
    result = extract(data, CUT, SERVICES, old)
    assert result["60"]["samples"] == [600, 59]
    assert result["600"]["samples"] == [600, 599]
    assert result["600"]["legacy_changed"] and result["600"]["best"] == 8


def test_visible_ties_abstain():
    data = series(range(-600, 600))
    data.loc[(data.time >= CUT) & (data.time < CUT + 60), "x_diskio"] += 2
    m = extract(data, CUT, SERVICES, REFERENCE)["60"]
    assert m["reason"] == "tie" and m["ties"] == 2 and m["pick"] is None


def test_near_zero_width_falls_back_to_population_standard_deviation():
    data = series(range(-600, 600))
    data.loc[data.time < CUT, "x_diskio"] = 0
    data.loc[data.time == CUT - 1, "x_diskio"] = 1
    score = round(11 * 600 / sqrt(599), 3)
    gap = (score - 8) / score
    ref = {
        "pick": "x",
        "leader": "x",
        "best": score,
        "metric": "x_diskio",
        "reason": None,
        "ties": 1,
        "second": gap,
        "other": gap,
        "original": 11.0,
    }
    m = extract(data, CUT, SERVICES, ref)["180"]
    assert m["best"] == score and m["pick"] == "x"


def test_rejects_wrong_order_or_reference():
    data = series(range(-600, 600))
    with pytest.raises(ValueError, match="reference"):
        extract(data, CUT, SERVICES, {**REFERENCE, "ties": 2})
    with pytest.raises(ValueError, match="order"):
        extract(data.iloc[::-1], CUT, SERVICES, REFERENCE)
