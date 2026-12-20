"""Measurement constraints and counterfactual contrasts, no Linux, cluster or Go required."""

from copy import deepcopy

import pytest

from experiments.business import cart_cpu_lab as lab
from experiments.business import cart_cpu_results as results


def _task(us):
    return {"late_us": 0, "duration_us": us}


def _sample(us):
    return {
        "requests": [_task(us) for _ in range(12)],
        "frontend": {"usage_usec": 1, "nr_periods": 2, "nr_throttled": 1, "throttled_usec": 1},
        "shipper": {"usage_usec": 2, "nr_periods": 4, "nr_throttled": 3, "throttled_usec": 3},
    }


@pytest.fixture
def rows():
    return [
        {
            "block": block,
            "frontend_m": f,
            "shipper_m": s,
            "samples": {
                shape: _sample(180_000 if f == 25 and shape == "burst" else 3000) for shape in shapes
            },
        }
        for block, (f, s), shapes in lab.plan()
    ]


def test_equal_rate_is_not_equal_latency(rows):
    report = results.analyze(rows)
    assert report["burst"]["all_rounds_met"]
    assert report["burst"]["slow"] == 72
    assert report["burst"]["requests"] == 144
    assert report["spaced"]["slow"] == 0
    assert not report["spaced"]["all_rounds_met"]
    for row in report["burst"]["rounds"]:
        assert row["frontend_gain_us"] == [177_000] * 2
        assert row["shipper_gain_us"] == [0, 0]


def test_one_round_of_conflicting_evidence_is_enough(rows):
    rows[1]["samples"]["burst"] = _sample(10_000)
    r = results.analyze(rows)["burst"]
    assert not r["all_rounds_met"]
    assert r["rounds"][0]["interaction_us"] == 170_000
    assert r["rounds"][0]["shipper_gain_us"] == [170_000, 0]
    assert r["rounds"][0]["frontend_gain_us"] == [177_000, 7000]


def test_same_size_shipper_effect_prevents_specific_claim(rows):
    for row in rows:
        if row["shipper_m"] == 20:
            row["samples"]["burst"] = _sample(210_000 if row["frontend_m"] == 25 else 33_000)
    report = results.analyze(rows)["burst"]
    assert not report["all_rounds_met"]
    assert report["rounds"][0]["shipper_gain_us"] == [30_000] * 2


def test_missing_repeat_or_scrambled_assignment_is_invalid(rows):
    for invalid in (rows[:1], rows[1:], rows[::-1], [rows[0], *rows]):
        with pytest.raises(ValueError):
            results.analyze(invalid)
    rows[0]["block"] = True
    with pytest.raises(ValueError):
        results.analyze(rows)


def test_frozen_panel_keeps_outlying_pairs_and_slow_requests():
    report = results.load(results.EXAMPLE)
    assert report["spaced"]["requests"] == report["burst"]["requests"] == 144
    assert report["spaced"]["slow"] == 0
    assert report["burst"]["slow"] == 2
    bursts = report["burst"]["rounds"]
    assert [r["threshold_met"] for r in bursts] == [False, False, True]
    assert [r["frontend_gain_us"] for r in bursts] == [
        [-1694.5, 45023.0],
        [95453.0, 44195.0],
        [25554.5, 121703.0],
    ]
    assert not report["burst"]["all_rounds_met"]
    assert not report["spaced"]["all_rounds_met"]
    assert all(t[1] > t[0] for r in bursts for t in r["throttles"][:1])


def test_cgroup_membership_only_own_worker(monkeypatch):
    from pathlib import Path

    originals = Path.read_text
    names = {
        "/proc/9/cgroup": "0::/transient/run-test.scope",
        "/sys/fs/cgroup/transient/run-test.scope/cpu.max": "2500 100000",
        "/sys/fs/cgroup/transient/run-test.scope/cgroup.procs": "9",
        "/sys/fs/cgroup/transient/cpu.max": "max 100000",
    }

    def read(path, *args, **kw):
        return names[path.as_posix()] if path.as_posix() in names else originals(path, *args, **kw)

    orig_resolve = Path.resolve

    def resolved(path, *args, **kwargs):
        if path.as_posix().startswith("/sys/fs/cgroup/"):
            return path
        return orig_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(Path, "resolve", resolved)
    group = lab._group(9, 25)
    assert group.name == "run-test.scope"
    with pytest.raises(ValueError):
        lab._group(9, 20)
    names[(group / "cgroup.procs").as_posix()] = "9\n12"
    with pytest.raises(ValueError):
        lab._group(9, 25)
    names[(group / "cgroup.procs").as_posix()] = "9"
    names[(group.parent / "cpu.max").as_posix()] = "5000 100000"
    with pytest.raises(ValueError):
        lab._group(9, 25)


@pytest.mark.parametrize(
    "key,value",
    [("late_us", -1), ("late_us", True), ("duration_us", 0), ("duration_us", float("nan")), ("raw", 0)],
)
def test_bad_request_invalidates_whole_panel(rows, key, value):
    rows[-1]["samples"]["burst"]["requests"][-1][key] = value
    with pytest.raises(ValueError):
        results.analyze(rows)


def test_reset_or_negative_cpu_measurements_rejected(rows):
    before = {k: 100 for k in lab._KEYS}
    for key in lab._KEYS:
        after = {k: 101 for k in lab._KEYS}
        after[key] = 99
        with pytest.raises(ValueError):
            lab._delta(before, after)
        copy = deepcopy(rows)
        copy[1]["samples"]["spaced"]["frontend"][key] = -1
        with pytest.raises(ValueError):
            results.analyze(copy)


def test_no_request_or_shape_dropped(rows):
    row = rows[0]["samples"]
    row["burst"]["requests"].pop()
    with pytest.raises(ValueError):
        results.analyze(rows)
    del row["burst"]
    with pytest.raises(ValueError):
        results.analyze(rows)
