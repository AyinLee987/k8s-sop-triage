"""R319. Preserve ordering, clock checks, pair denominators, and simple alternatives."""

from copy import deepcopy
from fractions import Fraction

import pytest

from scripts import overtake_score as s


def test_adjacent_order_and_boundaries():
    ms = s.MS
    rows = [
        [0, 600 * ms, 5, 600, False, 2],
        [1, 590 * ms, 4, 590, False, 1],
        [50 * ms + 1, 580 * ms - 1, 3, 530, False, 1],
        [150 * ms + 1, 570 * ms, 2, 420, False, 1],
        [150 * ms + 1, 560 * ms, 1, 410, False, 1],
        [150 * ms, 550 * ms, 0, 400, False, 2],
        [151 * ms, 530 * ms, 6, 379, False, 2],
    ]
    stats = s.cuts(rows)
    assert stats["adjacent"] == [1, 2]
    assert stats["near"] == [0, 1] and stats["far"] == [1, 1]
    assert stats["same"] == [1, 1] and stats["unique"] == [0, 1]
    assert stats["excluded"] == {"tie": 1, "backward": 1, "far": 1, "order_conflict": 1}


def test_background_filtering_join_and_dispersion():
    ms = s.MS
    rows = [
        [0, 600 * ms, 1, 600, False, 1],
        [20 * ms, 650 * ms, 2, 630, True, 2],
        [50 * ms, 568 * ms, 0, 518, False, 1],
    ]
    r = s.analyze({"rows": rows})
    assert r["all"]["adjacent"] == [1, 2] and r["main"]["adjacent"] == [1, 1]
    assert r["spread"] == 82
    assert s.dispersion([[0, 0, 0, n] for n in range(10)]) == 8
    assert s.dispersion([]) is None
    assert s.analyze(None) is None


def test_permutation_controls_keep_start_gap_and_edges():
    # Different 10-second intervals. Reversing the durations can never invert the pair.
    ms = s.MS
    rows = [
        [9990 * ms, 10590 * ms, 1, 600, False, 1],
        [10010 * ms + 1, 10579 * ms + 1, 0, 569, False, 0],
    ]
    c = s.shuffle_stat(rows, True)
    assert c["exchangeable"] == 0 and c["sum"] == s.REPS
    assert c["histogram"] == [[1, s.REPS]]
    g = s.shuffle_stat(rows, False)
    assert g == s.shuffle_stat(rows, False) and g["exchangeable"] == 2
    assert g["on_logged_ms"] == 1 and 0 < g["sum"] < s.REPS
    assert sum(f for _, f in g["histogram"]) == s.REPS
    rows[1][3] += 1
    assert s.shuffle_stat(rows, False)["sum"] == 0


def scene(pos):
    r = {
        "n": 24,
        "adjacent": [pos, 12],
        "near": [pos, 9],
        "far": [0, 3],
        "unique": [pos, 10],
    }
    ref = {"sum": s.REPS, "exchangeable": 13}
    return {
        "main": r,
        "all": deepcopy(r),
        "spread": 110,
        "global": ref,
        "short": dict(ref),
    }


def test_compare_and_abstention():
    row = scene(6)
    assert s.value(row, "strata") == Fraction(1, 3)
    assert s.value(row, "short") == Fraction(5, 12)
    assert s.value(row, "unique") == Fraction(3, 5)
    assert s.value(None, "adjacent") is None
    row["short"]["exchangeable"] = 12
    row["main"]["far"] = [0, 2]
    assert s.value(row, "short") is None
    assert s.value(row, "strata") is None


@pytest.mark.parametrize(
    "issue",
    ["all", "short", "archive", "spread", "unique", "missing", "strata", "equal"],
)
def test_all_criteria_must_hold(issue):
    data = {k: scene(5 if k in s.NEW_A else 2) for k in s.CASES}
    assert s.decide(data)["consider_validation"]
    a = data[s.NEW_A[0]]
    if issue == "all":
        a["all"]["adjacent"] = [1, 12]
    elif issue == "short":
        a["short"]["sum"] = 5 * s.REPS
    elif issue == "archive":
        data[s.OLD_N[0]]["main"]["adjacent"] = [1, 9]
    elif issue == "spread":
        for k in s.NEW_N:
            data[k]["spread"] += 1
    elif issue == "unique":
        a["main"]["unique"] = [3, 9]
    elif issue == "missing":
        data[s.NEW_N[0]] = None
    elif issue == "equal":
        a["main"]["adjacent"] = [2, 12]
    else:
        a["main"]["near"] = [1, 9]
    assert not s.decide(data)["consider_validation"]


def test_released_trials_filter_clocks_and_keep_the_simple_counterexample():
    batch = s.load_inputs()
    outcome = s.verified()
    assert outcome["checks"]["spread"] == "lower"
    assert all(v == "higher" for k, v in outcome["checks"].items() if k != "spread")
    assert not outcome["consider_validation"]
    assert batch["R318-H03"]["step"] == 16
    assert batch["R318-H03"]["clock_drop"] == 2
    cases = [outcome["scenes"][k] for k in s.CASES[-4:]]
    assert [r["main"]["adjacent"] for r in cases] == [
        [1, 25],
        [7, 22],
        [4, 26],
        [0, 20],
    ]
    assert [r["spread"] for r in cases] == [194, 177, 183, 185]
    assert [r["short"]["on_logged_ms"] for r in cases] == [1, 7, 4, 0]
    assert [r["short"]["exchangeable"] for r in cases] == [208, 203, 201, 194]
