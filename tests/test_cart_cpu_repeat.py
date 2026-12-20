"""Repeated no-change and quota contrasts, using small fabricated request panels."""

from collections import Counter
from contextlib import nullcontext
from itertools import pairwise, permutations

import pytest

from experiments.business import cart_cpu_lab as lab
from experiments.business import cart_cpu_repeat as repeat
from experiments.business import cart_cpu_stability as stability


def _burst(us):
    cpu = {"usage_usec": 4000, "nr_periods": 2, "nr_throttled": 0, "throttled_usec": 0}
    return {
        "requests": [{"late_us": 88, "duration_us": us} for _ in range(12)],
        "frontend": cpu,
        "shipper": cpu.copy(),
    }


@pytest.fixture
def rows():
    return [
        {
            "block": n,
            "frontend_m": f,
            "shipper_m": s,
            "planned_gap_us": 5400000,
            "bursts": [_burst(23000 if f == 25 else 3000) for _ in range(2)],
        }
        for n, (f, s) in repeat.plan()
    ]


def test_each_order_position_and_predecessor_once():
    plans = [[q for n, q in repeat.plan() if n == i] for i in range(1, 5)]
    assert all(Counter(p) == Counter(lab._QUOTAS) for p in plans)
    assert all(Counter(p) == Counter(lab._QUOTAS) for p in zip(*plans, strict=True))
    assert Counter(pair for row in plans for pair in pairwise(row)) == Counter(permutations(lab._QUOTAS, 2))


def test_both_repeats_use_same_workers_and_fixed_target_gap(monkeypatch):
    seen = []

    def workers(work, quotas):
        return nullcontext((object(), object(), object()))

    def sample(pool, work, shape, front, shipper, *, target):
        seen.append((pool, front, shipper, shape, target))
        return len(seen)

    monkeypatch.setattr(lab, "_workspace", nullcontext)
    monkeypatch.setattr(lab, "_workers", workers)
    monkeypatch.setattr(lab, "_sample", sample)
    rows = list(repeat.measure("fake"))
    assert [r["bursts"] for r in rows] == [[i, i + 1] for i in range(1, 33, 2)]
    assert len({x[1] for x in seen}) == 16
    for a, b in zip(seen[::2], seen[1::2], strict=True):
        assert a[:4] == b[:4]
        assert a[3] == "burst"
        assert b[4] - a[4] == pytest.approx(5.4)


def test_shape_comparison_cannot_overwrite_a_repeat():
    with pytest.raises(ValueError):
        lab._pair(None, (25, 20), ("burst", "burst"))


def test_inclusive_frontend_threshold_and_disjoint_restart_pairs(rows):
    report = stability.analyze(rows)
    assert report["all_stable"]
    assert report["requests"] == 384
    assert report["frontend"] == {"pairs": 16, "faster": 16, "slower": 0, "max_abs_us": 20000}
    assert (
        report["same_workers"]
        == report["different_workers"]
        == report["shipper"]
        == {"pairs": 16, "faster": 0, "slower": 0, "max_abs_us": 0}
    )
    assert [r["blocks"] for r in report["cross_round"]] == [[1, 2], [3, 4]]


@pytest.mark.parametrize("i", [0, 1])
def test_unchanged_setting_crosses_boundary_even_when_both_panels_pass(rows, i):
    rows[1]["bursts"][i] = _burst(43000)
    report = stability.analyze(rows)
    assert not report["all_stable"]
    assert all(b["threshold_met"] for r in report["rounds"] for b in r["bursts"])
    assert [r["stable"] for r in report["rounds"]] == [False, True, True, True]
    assert report["same_workers"] == {"pairs": 16, "faster": 1 - i, "slower": i, "max_abs_us": 20000}
    assert report["different_workers"]["faster"] == 1
    assert report["cross_round"][0]["unchanged_gain_us"][1][i] == 20000
    assert report["cross_round"][1]["unchanged_gain_us"] == [[0, 0]] * 4


def test_second_panel_cannot_be_averaged_away(rows):
    rows[0]["bursts"] = [_burst(23001), _burst(22999)]
    result = stability.analyze(rows)
    assert not result["all_stable"]
    assert result["same_workers"]["max_abs_us"] == 2
    assert [b["threshold_met"] for b in result["rounds"][0]["bursts"]] == [True, False]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("block", True),
        ("planned_gap_us", 5400000.0),
        ("planned_gap_us", 5320000),
        ("bursts", [_burst(5000)]),
        ("frontend_m", 200),
        ("shipper_m", 200),
        ("extra", 0),
    ],
)
def test_reject_bad_assignments_or_missing_observations(rows, key, value):
    rows[0][key] = value
    with pytest.raises(ValueError):
        stability.analyze(rows)


def test_measured_no_change_can_match_the_apparent_improvement():
    data = stability.load(stability.EXAMPLE)
    assert data["requests"] == 384 and data["slow"] == 23
    assert data["same_workers"] == {"pairs": 16, "faster": 7, "slower": 0, "max_abs_us": 148786}
    assert data["same_by_frontend_m"]["25"]["faster"] == 7
    assert data["same_by_frontend_m"]["200"]["faster"] == 0
    assert data["different_workers"] == {"pairs": 16, "faster": 4, "slower": 1, "max_abs_us": 105100.5}
    assert data["frontend"]["faster"] == 15
    assert data["shipper"]["faster"] == 5
    assert sum(b["threshold_met"] for r in data["rounds"] for b in r["bursts"]) == 3
    assert not any(r["stable"] for r in data["rounds"])
    assert not data["all_stable"]


def test_no_missing_repeats_bad_requests_or_reordering(rows):
    for bad in [rows[:-1], rows[1:] + rows[:1], rows + [rows[0]]]:
        with pytest.raises(ValueError):
            stability.analyze(bad)
    rows[-1]["bursts"][1]["requests"][0]["duration_us"] = True
    with pytest.raises(ValueError):
        stability.analyze(rows)
