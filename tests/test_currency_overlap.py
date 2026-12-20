import hashlib
import math

import pytest

from experiments.business import currency_overlap as exp
from triage.interval_coverage import longest_gap


def gap(windows, ticks):
    return longest_gap(windows, ticks, same_clock=True, complete=True)


def test_long_intervals_are_clipped():
    windows = [(0, 240), (10, 220)]
    assert gap(windows, [-500, 11, 45, 100, 165, 219, 700]) == 65
    assert gap(windows, [-500, 700]) == 210
    assert gap(windows, [10, 220]) == 210
    assert gap([(0, 1), (1, 2)], [-5, 7]) is None
    assert gap([(0, 2), (1, 3)], [-5, 7]) == 1
    assert gap(windows, [11, 50, 150, 220]) is None
    assert gap(windows, [-50, 90, 219]) is None
    for args in ({}, {"same_clock": True}, {"complete": True}, {"same_clock": 1, "complete": True}):
        assert longest_gap(windows, [-1, 700], **args) is None


@pytest.mark.parametrize(
    "windows,ticks",
    [
        ([], [0, 2]),
        ([(0, 1)], []),
        ([(0, 1)], [1]),
        ([(0, float("inf"))], [0, 5]),
        ([(0, 1)], [0, 1, 1, 2]),
        ([(0, 1)], [0, 2, 1]),
        ([(0, 1)], [0, math.nan, 2]),
        ([(False, 1)], [0, 2]),
        ([(0, 1)], [0, "2"]),
        ([(1, 0)], [0, 1]),
        ([1], [0, 2]),
        ([(0, 1)], [0, True]),
    ],
)
def test_unverified_intervals(windows, ticks):
    assert gap(windows, ticks) is None


def test_recorded_trial():
    data = exp.read_record()
    assert (
        hashlib.sha256(exp.SAMPLE.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        == "39b123a115b203916c699a620ed74046027707c735a10cabbbb0c8819d899475"
    )
    results = exp.summarize(data)
    methods = results["by_method"]
    assert len(data["rows"]) == 36 and results["eligible_for_trial"]
    assert [methods[k]["total"]["hit"] for k in exp.METHODS] == [18, 21, 18, 27, 36]
    assert methods["guarded"]["before"] == {"hit": 6, "ambiguous": 6}
    assert methods["peak"]["total"] == {"hit": 18, "wrong": 6, "conflict": 12}
    assert methods["new_count"]["after"] == {"wrong": 3, "conflict": 6, "hit": 3}
    for r in data["rows"]:
        actual = exp.analyze(r)
        assert actual["overlap"] == {r["mode"]}
        if r["mode"] == "queue" and r["zone"] == "after":
            assert actual["new_count"] == actual["peak"] == {"block"}
        public = {k: r[k] for k in ("pair", "check", "callbacks", "baseline", "early", "ticks")}
        assert exp.analyze(public) == actual


def test_reject_bad_measurements():
    for change in (
        lambda r: r.update(zone="clean"),
        lambda r: r.update(recorded=True),
        lambda r: r["callbacks"].pop(),
        lambda r: r["callbacks"].reverse(),
        lambda r: r["adjacent"].reverse(),
        lambda r: r.update(adjacent=[0, 300]),
        lambda r: r["callbacks"].append(4),
    ):
        data = exp.read_record()
        change(next(r for r in data["rows"] if r["zone"] == "after"))
        with pytest.raises(ValueError):
            exp.verify(data)


def test_no_coverage_keeps_both_explanations():
    q = next(r for r in exp.read_record()["rows"] if r["mode"] == "queue")
    incomplete = dict(q, callbacks=[0, 25])
    assert exp.analyze(incomplete)["overlap"] == {"block", "queue"}
    assert exp.outcome({"block", "queue"}, "relay") == "excluded"


def test_cumulative_peak_and_total_gap_count_cannot_date_a_stall():
    q = next(r for r in exp.read_record()["rows"] if r["mode"] == "queue" and r["zone"] == "after")

    def metrics(ticks):
        return exp.evidence(q["pair"], ticks, q["baseline"], q["early"], q["ticks"])

    # Same long gap count, reversed order, independent of actual injection timestamps.
    first = metrics([-1, 222, 245, 268, 291, 314, 337, 360, 383, 406, 429, 452])
    last = metrics([-1, 22, 45, 68, 91, 114, 137, 160, 183, 206, 229, 452])
    assert first["new_count"] == last["new_count"] == 1
    assert first["overlap"] > 200 and last["overlap"] < 40
