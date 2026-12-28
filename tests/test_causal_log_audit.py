"""Synthetic causal logs with independent monotonic clock origins."""

import json
from copy import deepcopy

import pytest

from scripts.causal_log_audit import assess

MS = 1_000_000


def _query(rows, at):
    limit = rows[at][2]
    return {
        "at": at,
        "effective_ns": [limit, limit],
        "got": [i for i, r in enumerate(rows) if r[2] >= limit],
    }


def _sample():
    rows = []
    for k in range(300):
        for t, origin in [(250, 250), (260, 260), (460, 260), (470, 250)]:
            clock = (k * 500 + t) * MS
            rows.append([clock, clock - origin * MS, clock])
    return {"rows": rows, "queries": [_query(rows, 396)]}


def test_serial_order_and_distinct_monotonic_origins():
    data = _sample()
    saved = deepcopy(data)
    report = assess(data)
    assert json.loads(json.dumps(report)) == report
    assert data == saved
    for stats in report["order"].values():
        assert stats["pairs"] == 1199
        assert stats["equal"] == stats["reversed"] == stats["affected_requests"] == 0
        assert stats["first_reversal_at"] is None
    for process in report["process"].values():
        assert process["adjacent_wall"]["n"] == 599
        assert process["call_wall"]["n"] == 300
        assert process["call_wall"] == process["call_prefix"]
        assert (
            process["call_wall"]["min_error_ns"]
            == process["call_wall"]["max_error_ns"]
            == 0
        )
    (q,) = report["queries"]
    assert (q["at"], q["request"], q["got_at"]) == (396, 100, True)
    assert q["causal"] == q["prefix"] == q["effective"]
    assert q["prefix"]["expected"] == q["got"] == 804
    assert q["prefix"]["same_second"] == 8 and q["prefix"]["equal"] == 1
    assert q["prefix"]["miss"] == q["prefix"]["extra"] == 0


def test_cross_request_reversal_and_ties_do_not_count_requests_twice():
    data = _sample()
    rows = data["rows"]
    rows[1][0] = rows[0][0]
    rows[2][0] = rows[0][0]
    rows[4][0] = rows[3][0] - 1
    rows[5][0] = rows[4][0] - 3
    wall = assess(data)["order"]["wall"]
    assert wall["equal"] == 2 and wall["equal_requests"] == 1
    assert (
        wall["reversed"] == wall["reversed_requests"] == wall["affected_requests"] == 2
    )
    assert wall["largest_reversal_ns"] == 3 and wall["first_reversal_at"] == 3


def test_exact_50_ms_threshold_both_directions_and_negative_call_durations():
    data = _sample()
    rows = data["rows"]
    rows[2][0] -= 50 * MS
    rows[3][0] -= 50 * MS - 1
    rows[6][0] -= 201 * MS
    rows[7][0] -= 221 * MS
    process = assess(data)["process"]
    for name, shift in [("server", 201), ("client", 221)]:
        p = process[name]
        assert p["call_wall"]["negative"] == 1 and p["call_prefix"]["negative"] == 0
        assert p["call_wall"]["min_error_ns"] == -shift * MS
        assert p["adjacent_wall"]["max_error_ns"] == shift * MS
        expected = 2 if name == "server" else 1
        assert (
            p["adjacent_wall"]["shorter_50ms"]
            == p["adjacent_wall"]["longer_50ms"]
            == expected
        )
        assert (
            p["call_wall"]["shorter_50ms"] == expected
            and p["call_wall"]["longer_50ms"] == 0
        )


def test_first_reversed_prefix_at_zero_and_inclusive_timestamp_ties():
    data = _sample()
    rows = data["rows"]
    rows[1][2] = rows[0][2] - 1
    rows[2][2] = rows[0][2] - 2
    rows[3][2] = rows[0][2]
    data["queries"].append(_query(rows, 0))
    report = assess(data)
    assert report["order"]["prefix"]["first_reversal_at"] == 0
    assert report["order"]["prefix"]["reversed"] == 2
    assert report["process"]["server"]["call_prefix"]["negative"] == 1
    q = report["queries"][1]
    assert q["request"] == 1 and q["causal"]["miss"] == 2
    assert q["prefix"]["miss"] == q["effective"]["extra"] == 0
    assert q["prefix"]["equal"] == 2 and q["got_at"]


def test_per_container_thresholds_and_omitted_boundary():
    data = _sample()
    q = data["queries"][0]
    limit = q["effective_ns"][0]
    q["effective_ns"][1] = limit // (1000 * MS) * (1000 * MS)
    q["got"] = [393, 394, *range(397, 1200)]
    results = assess(data)["queries"][0]
    assert not results["got_at"]
    for k in ("prefix", "causal", "effective"):
        assert results[k]["at_expected"]
        assert (
            results[k]["miss"]
            == results[k]["miss_equal"]
            == results[k]["miss_same_second"]
            == 1
        )
    assert results["prefix"]["extra"] == results["prefix"]["extra_same_second"] == 2
    assert (
        results["effective"]["extra"] == 0 and results["effective"]["expected"] == 806
    )


def test_tied_rows_before_boundary_count_as_extras_only_by_causal_order():
    data = _sample()
    rows = data["rows"]
    rows[395][2] = rows[396][2]
    data["queries"][0] = _query(rows, 396)
    q = assess(data)["queries"][0]
    assert q["causal"]["extra_equal"] == q["causal"]["extra"] == 1
    assert q["prefix"]["equal"] == 2 and q["prefix"]["extra"] == 0


@pytest.mark.parametrize(
    "bad", [None, [], [0, 1], [0, 1, 2, 3], [False, 0, 0], [1, -1, 2], [1, 0, 1.0]]
)
def test_malformed_event(bad):
    data = _sample()
    data["rows"][0] = bad
    with pytest.raises(ValueError):
        assess(data)


@pytest.mark.parametrize(
    "change",
    [
        {"got": [2, 1]},
        {"got": [0, 0]},
        {"got": [1200]},
        {"got": [-1]},
        {"got": [True]},
        {"at": 396.0},
        {"at": 395},
        {"effective_ns": [1]},
        {"effective_ns": [1, False]},
        {"unknown": []},
    ],
)
def test_malformed_query(change):
    data = _sample()
    data["queries"][0].update(change)
    with pytest.raises(ValueError):
        assess(data)


def test_require_diagnostic_query_only_on_first_prefix_reversal():
    data = _sample()
    data["queries"].append(_query(data["rows"], 2))
    with pytest.raises(ValueError):
        assess(data)
    data["rows"][1][2] = 10
    with pytest.raises(ValueError):
        assess(data)
    data["queries"].pop()
    with pytest.raises(ValueError):
        assess(data)


def test_missing_record_short_wait_and_monotonic_regression_fail_closed():
    data = _sample()
    rows = data["rows"]
    with pytest.raises(ValueError):
        assess(data | {"rows": rows[:-1]})
    rows[2][1] -= 1
    with pytest.raises(ValueError):
        assess(data)
    rows[2][1] += 1
    rows[4][1] = rows[3][1] - 1
    with pytest.raises(ValueError):
        assess(data)
