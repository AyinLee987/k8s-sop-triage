"""Synthetic tests for R171 using known intervals and opposite reference directions."""

from copy import deepcopy

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414

from scripts import checkout_phase_reference as c

S = c.MS


def test_impossible_pair_is_retained_as_unknown():
    unknown = ((0, 50 * S),) * 2
    assert c.constraints(50 * S, None, 20) == unknown
    assert c.constraints(50 * S, (30 * S, 21 * S), 0) == unknown
    assert c.constraints(50 * S, (30 * S, 21 * S), 5) == (
        (25 * S, 35 * S),
        (16 * S, 26 * S),
    )
    assert c.constraints(50 * S, (S, S), 20) == ((0, 21 * S),) * 2


def test_unknown_is_retained_in_both_order_statistics():
    entries = [(200 * S, (t * S, S)) for t in range(1, 12)] + [(200 * S, None)]
    out = c.medians(entries, 0)
    assert out["pre"] == [5.5 * S, 6.5 * S]
    assert out["post"] == [S, S] and out["rejected"] == 1


def test_strict_superiority_and_positive_change():
    assert (
        c.compare({"pre": [20, 30], "post": [10, 20]}, {"pre": [0, 0], "post": [0, 0]})[
            "choice"
        ]
        is None
    )
    assert (
        c.compare({"pre": [20, 30], "post": [10, 19]}, {"pre": [0, 0], "post": [0, 0]})[
            "choice"
        ]
        == "pre"
    )
    assert (
        c.compare(
            {"pre": [20, 30], "post": [10, 19]}, {"pre": [40, 50], "post": [20, 30]}
        )["choice"]
        is None
    )


def test_both_controls_and_direction_agreement():
    def row(x, y):
        return {"pre": [x, x], "post": [y, y]}

    rows = [{"A": row(6, 3), "B": row(200, 3)} for _ in c.ORDER]
    for i in (1, 9):
        rows[i]["A"] = row(140, 70)
    r = c.comparisons(rows)
    assert [t["window"] for t in r if t["flip"]] == [2, 10]
    assert r[0]["controls"] == [1, 6] and r[-1]["controls"] == [6, 11]
    assert r[0]["parallel"]["choice"] == "post" and r[0]["same"] == "pre"
    rows[0]["A"] = row(120, 3)
    assert [t["window"] for t in c.comparisons(rows) if t["flip"]] == [10]


def test_no_warmup_and_no_effect_of_the_first_two_timings(source):
    original = deepcopy(source)
    results = c.measure(source)
    assert source == original and len(results) == 4
    assert len(results["20"]["comparisons"]) == 10
    assert c.overview({"a": results, "b": results})["passed"] is False
    w = source["windows"][0]
    original_rows = c.group_rows(w)
    for k in (0, 1):
        w["markers"][k] = [0, 0, 0]
    assert c.group_rows(w) == original_rows


def test_invalid_clock_is_not_subtracted(source):
    w = source["windows"][0]
    side = w["payload"][2][2][1]
    w["markers"][2][1] = 0
    rows = c.group_rows(w)
    assert rows[side][0][1] is None
    assert c.medians(rows[side], 20)["rejected"] == 1
    w["markers"].pop()
    with pytest.raises(ValueError):
        c.group_rows(w)
