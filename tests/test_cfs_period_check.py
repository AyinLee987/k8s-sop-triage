"""Cross-check synthetic cumulative CFS counters in process order, offline."""

import pytest

from scripts.cfs_period_check import assess, check, evidence


def observation(start=14, end=74, periods=100):
    return {
        "first": [4000, start, 100],
        "last": [9000, end, 100 + periods],
        "counts": [end - start, periods],
    }


def samples():
    # Both targets lie on plateaus. Wall time jumps back at both of them.
    return [
        [3900, 9, 90],
        [4000, 14, 100],
        [2500, 14, 100],
        [4200, 19, 110],
        [8800, 69, 190],
        [9000, 74, 200],
        [7800, 74, 200],
        [9200, 79, 210],
    ]


def rejected(row, trace):
    result = check(row, trace)
    assert result["state"] == "unknown"
    assert result["compatible"] is False
    assert isinstance(result["reason"], str) and result["reason"]
    return result


def test_strict_outer_neighbors_and_reversed_wall_clock():
    row, trace = observation(), samples()
    result = check(row, trace)
    assert result["compatible"] is True
    assert result["bounds"] == [[0, 3], [4, 7]]
    assert result["interval"] == [50, 70]
    assert result["state"] == "high"
    assert trace == samples()
    row["first"][0], row["last"][0] = 500, 100
    for i, point in enumerate(trace):
        point[0] = 100 - i
    assert check(row, trace) == result


@pytest.mark.parametrize(
    "start,end,periods,hits,interval,state",
    [
        (14, 74, 100, [9, 19, 68, 79], [49, 70], "unknown"),
        (10, 14, 100, [10, 11, 11, 15], [0, 5], "low"),
        (10, 14, 100, [10, 11, 11, 16], [0, 6], "unknown"),
        (10, 10, 100, [8, 10, 10, 12], [0, 4], "low"),
        (10, 110, 100, [0, 20, 100, 120], [80, 100], "high"),
        (10, 35, 50, [10, 10, 35, 35], [25, 25], "high"),
        (10, 35, 49, [10, 10, 35, 35], [25, 25], "unknown"),
        (10, 10, 49, [10, 10, 10, 10], [0, 0], "unknown"),
    ],
)
def test_full_interval_not_point_estimate(start, end, periods, hits, interval, state):
    totals = [90, 110, 90 + periods, 110 + periods]
    trace = [[i, h, totals[i]] for i, h in enumerate(hits)]
    result = check(observation(start, end, periods), trace)
    assert result["bounds"] == [[0, 1], [2, 3]]
    assert result["compatible"] is True
    assert result["interval"] == interval
    assert result["state"] == state


@pytest.mark.parametrize("start,end", [(8, 74), (14, 80), (20, 80)])
def test_cumulative_hits_must_fit_both_frozen_brackets(start, end):
    # Even the right delta can come from a different instance.
    result = rejected(observation(start, end), samples())
    assert result["bounds"] == [[0, 3], [4, 7]]
    assert result["interval"] is None


@pytest.mark.parametrize("side", [0, -1])
def test_exact_matches_do_not_replace_missing_or_distant_outer_points(side):
    trace = samples()
    trace[side][2] += -1 if side == 0 else 1
    assert rejected(observation(), trace)["bounds"] is None
    del trace[side]
    assert rejected(observation(), trace)["bounds"] is None


def test_sorting_by_wall_time_would_hide_a_counter_reset():
    trace = samples()
    trace[3], trace[4] = trace[4], trace[3]
    rejected(observation(), trace)


def test_distinguish_period_reset_from_impossible_cumulative_hits():
    trace = samples()
    trace[2][2] = 99  # Periods decrease with no change in hits.
    assert rejected(observation(), trace)["bounds"] is None
    # Each delta is valid, but the cumulative total exceeds its denominator.
    trace = [[1, 91, 90], [2, 111, 110], [3, 191, 190], [4, 211, 210]]
    result = rejected(observation(100, 200), trace)
    assert result["bounds"] == [[0, 1], [2, 3]]


@pytest.mark.parametrize(
    "index,hits,total",
    [
        (0, -1, 90),
        (0, 9, 8),
        (2, 15, 100),
        (2, 13, 100),
        (3, 13, 110),
        (3, 25, 110),
        (3, 19.0, 110),
        (3, 19, "110"),
        (7, 79, 2**53),
    ],
)
def test_invalid_process_counters_fail_closed(index, hits, total):
    trace = samples()
    trace[index][1:] = [hits, total]
    rejected(observation(), trace)


@pytest.mark.parametrize(
    "field,index,value",
    [
        ("counts", 0, 61),
        ("counts", 1, 99),
        ("counts", 0, 60.0),
        ("first", 1, 14.0),
        ("last", 2, 200.0),
        ("first", 1, True),
        ("last", 1, 2**53),
    ],
)
def test_row_counts_are_exact_and_consistent(field, index, value):
    row = observation()
    row[field][index] = value
    rejected(row, samples())


def test_largest_exact_integer_is_valid_but_not_the_next():
    row, trace = observation(), samples()
    for point in [row["first"], row["last"], *trace]:
        point[2] += 2**53 - 1 - 210
    assert check(row, trace)["state"] == "high"
    trace[-1][2] += 1
    rejected(row, trace)


def test_unavailable_or_malformed_inputs_are_not_low():
    rejected(None, samples())
    rejected(observation() | {"status": "restart"}, samples())
    rejected(observation(periods=0, end=14), samples())
    rejected(observation(), [])
    rejected(observation(), [*samples(), [1, 1]])


def test_off_diagonal_includes_all_ordered_swaps_without_filtering_real_pairs():
    def member(busy):
        row = observation() if busy else observation(5, 5)
        trace = samples()
        if not busy:
            for point in trace:
                point[1] = 5
        return {**row, "process": trace, "quota_us": [5000, 100000]}

    data = {"pods": {}, "table": {}, "pause_ms": 30000}
    for pod in ("quiet", "app-only", "aux-only", "dual"):
        app = pod in ("app-only", "dual")
        aux = pod in ("aux-only", "dual")
        data["pods"][pod] = {"server": member(app), "shipper": member(aux)}
        data["table"][pod] = [60 * (app + aux), 200]

    result = assess(data)
    # Four identical traces of each kind admit 2 * 4 * 3 incorrect pairings.
    assert result["off_diagonal"] == {"compatible": 24, "hit_range": 32}
    assert result["opposite"] == {"hit_range": 4}
    assert result["both_high_confirmed"] and result["both_sides_confirmed"]
    assert {item["clock"] for item in result["members"].values()} == {"unknown"}
    del data["pods"]["app-only"]["shipper"]["process"][0]
    partial = assess(data)
    assert partial["both_high_confirmed"] and not partial["both_sides_confirmed"]
    assert partial["off_diagonal"]["period_range"] == 7
    del data["pods"]["aux-only"]["shipper"]["process"][0]
    assert not assess(data)["both_high_confirmed"]


@pytest.mark.parametrize(
    "filename,high,low,clock,hits,swaps,strict",
    [
        ("CFS_LIVE.json", 4, 0, 0, 30, 10, 7),
        ("CFS_PERIOD_REPLAY.json", 4, 3, 7, 25, 15, 14),
    ],
)
def test_published_evidence(filename, high, low, clock, hits, swaps, strict):
    result = evidence(filename)
    rows = list(result["members"].values())
    assert sum(r["state"] == "high" for r in rows) == high
    assert sum(r["state"] == "low" for r in rows) == low
    assert sum(r["clock"] != "unknown" for r in rows) == clock
    assert result["both_high_confirmed"] and result["both_sides_confirmed"] == bool(low)
    assert result["off_diagonal"] == {
        "period_range": 16,
        "hit_range": hits,
        "compatible": swaps,
    }
    assert result["opposite"] == {"period_range": 2, "hit_range": 2}
    assert result["posthoc_side_increments"] == {"paired": 8, "swapped": strict}
