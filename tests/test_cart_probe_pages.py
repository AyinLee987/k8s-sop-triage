"""Synthetic paired exports and the public R51 bundle. No R147 capture needed."""

import json
from types import SimpleNamespace

import pytest

from scripts import cart_probe_pages as projection


def _source(data):
    return SimpleNamespace(read_text=lambda encoding: json.dumps(data))


def _snapshot(side, n, slow):
    pod, container = projection.pair.TARGETS[side]
    return {
        "namespace": "copy",
        "uid": side,
        "epoch": "1",
        "pod": pod,
        "container": container,
        "count": n,
        "inf": n,
        "le": n - slow,
        "total": (n + 3 * slow) / 16,
        "success": n,
        "failed": None,
        "unknown": None,
    }


@pytest.fixture
def windows(monkeypatch):
    data = []
    slow = {"C": 0, "R": 0}
    for stage, delay in enumerate(projection.pair.DELAYS, 1):
        at = 90 * (stage - 1)
        n = stage * 5
        before = {s: _snapshot(s, n, slow[s]) for s in "CR"}
        for side in "CR":
            slow[side] += 4 if side == delay else 1
        after = {s: _snapshot(s, n + 5, slow[s]) for s in "CR"}
        rows = [[-1, 654_321_000, 0, True], [0, 765_432_100, 0, True]]
        rows.extend(
            [i, 100_000_000 + int(i <= (20 if delay else 4)), 0, True]
            for i in range(1, 25)
        )
        reads = stage * 25
        data.append(
            {
                "stage": stage,
                "delay": delay,
                "completed": True,
                "before": {"at": at, "took": 0.1, "values": before},
                "after": {"at": at + 65, "took": 0.1, "values": after},
                "payload": [
                    stage,
                    333_000_000 if stage == 1 else None,
                    True if stage == 1 else None,
                    1,
                    0,
                    [reads, 0, 0, 0, 0],
                    [reads + 24, 0, 0, 0, 0],
                    rows,
                ],
                "queue": {"packets": 123456, "drops": 0} if delay else None,
            }
        )
    monkeypatch.setattr(projection.pair, "SOURCE", _source(data))
    return data


def _expected(n, slow):
    return {
        "success": n,
        "failed": 0,
        "unknown": 0,
        "bucket": slow is not None,
        "slow": slow,
    }


def test_only_the_intended_observations_survive(windows):
    pages = projection.pages()
    assert set(pages) == {(0, "B")} | {
        (stage, arm) for stage in range(1, 10) for arm in "ABCR"
    }
    for row in windows:
        stage, side = row["stage"], row["delay"]
        for arm in "ABCR":
            page = pages[stage, arm]
            assert projection.check(page) is None
            assert page == {
                "layout": "two_pods",
                "identity_ok": True,
                "window_ok": True,
                "business": {"n": 24, "slow": 20 if side else 4},
                "cart": _expected(
                    5, None if arm in "AC" else (4 if side == "C" else 1)
                ),
                "redis": _expected(
                    5, None if arm in "AR" else (4 if side == "R" else 1)
                ),
            }
            assert json.loads(json.dumps(page, allow_nan=False)) == page

    assert pages[0, "B"] == {
        "layout": "same_pod",
        "identity_ok": True,
        "window_ok": True,
        "business": {"n": 30, "slow": 30},
        "cart": _expected(6, 0),
        "redis": _expected(12, 0),
    }
    assert pages[2, "A"] == pages[4, "A"]
    pages[2, "B"]["cart"]["slow"] = 0
    pages[2, "B"]["business"]["slow"] = 0
    assert pages[2, "R"]["cart"]["slow"] == 4
    assert pages[2, "R"]["business"]["slow"] == 20


def test_original_indices_and_strict_business_threshold(windows, monkeypatch):
    data = json.loads(projection.trial.PAPER.read_text(encoding="utf-8"))
    for i in (59, 60, 89, 90):
        data["calls"][i]["elapsed_ms"] = 100
    data["calls"].reverse()
    monkeypatch.setattr(projection.trial, "PAPER", _source(data))
    assert projection.pages()[0, "B"]["business"] == {"n": 30, "slow": 28}
    data["samples"][2]["ordinary_ok"] = False
    with pytest.raises(ValueError):
        projection.pages()


def test_projection_can_withhold_a_valid_legacy_trial(windows, monkeypatch):
    data = json.loads(projection.trial.PAPER.read_text(encoding="utf-8"))
    counts = data["samples"][3]["counts"]["cart"]
    for field in ("success", "count", "inf", "le"):
        counts[field] -= 3
    assert projection.trial.evaluate(data)["supported"]
    monkeypatch.setattr(projection.trial, "PAPER", _source(data))
    with pytest.raises(ValueError, match="probe counts"):
        projection.pages()


@pytest.mark.parametrize("fault", ["missing", "invalid", "nonmatch"])
def test_no_release_on_an_incomplete_or_unconfirmed_experiment(windows, fault):
    if fault == "missing":
        windows.pop()
    elif fault == "invalid":
        windows[-1]["completed"] = False
    else:
        windows[-1]["payload"][-1][6][1] += (
            1  # Five slow calls no longer qualify as fast.
        )
    with pytest.raises(ValueError):
        projection.pages()


@pytest.mark.parametrize(("layout", "n"), [("two_pods", 24), ("same_pod", 30)])
def test_four_successes_required_for_both_layouts(layout, n):
    page = {
        "layout": layout,
        "identity_ok": True,
        "window_ok": True,
        "business": {"n": n, "slow": 20},
        "cart": _expected(4, 0),
        "redis": _expected(4, 0),
    }
    assert projection.check(page) is None
    for side in ("cart", "redis"):
        with pytest.raises(ValueError):
            projection.check({**page, side: _expected(3, 0)})


@pytest.mark.parametrize(
    ("group", "key", "value"),
    [
        (None, "stage", 1),
        (None, "layout", ["two_pods"]),
        (None, "layout", "same_pod"),
        (None, "window_ok", 1),
        (None, "identity_ok", False),
        ("business", "n", 24.0),
        ("business", "slow", True),
        ("business", "slow", -1),
        ("business", "slow", 25),
        ("business", "median_ms", 210),
        ("cart", "unknown", False),
        ("cart", "failed", 1),
        ("cart", "success", 5.0),
        ("cart", "bucket", False),
        ("cart", "slow", 6),
        ("cart", "slow", None),
        ("cart", "slow", False),
        ("redis", "bucket", 0),
        ("redis", "bucket", True),
        ("redis", "slow", 0),
        ("redis", "le", 4),
        ("redis", "total", 0.01),
    ],
)
def test_check_rejects_leaks_and_bad_values(group, key, value):
    page = {
        "layout": "two_pods",
        "identity_ok": True,
        "window_ok": True,
        "business": {"n": 24, "slow": 20},
        "cart": _expected(5, 4),
        "redis": _expected(5, None),
    }
    target = page if group is None else page[group]
    target[key] = value
    with pytest.raises(ValueError):
        projection.check(page)


@pytest.mark.parametrize("bad", [None, [], {}, {"cart": {}}])
def test_invalid_page_shape_is_a_value_error(bad):
    with pytest.raises(ValueError):
        projection.check(bad)
