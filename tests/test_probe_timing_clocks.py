"""Clock disagreement cannot convert an invalid primary observation into a valid one."""

import pytest

from experiments.business import probe_timing_clocks as c
from scripts import probe_timing_audit as a


def batch(wall):
    rows = []
    stamps = []
    for turn in range(12):
        for i, key in enumerate(sorted(c.p.fixture.PORTS)):
            dur = 100_000_000 + i * 1_000_000
            rows.append([turn, key, True, dur, turn * 12 + 0.11 * (i + 1)])
            at = int((100 + (turn * 12 + 0.11 * i) * wall / 133) * 1e9)
            stamps.append([at, at + dur])
    return {
        "before": 99,
        "after": 101 + wall,
        "elapsed": wall + 2,
        "version": 2,
        "batch": {"start": 100, "end": 100 + wall, "rows": rows, "ticks": stamps},
    }


def test_primary_rule_is_identical_and_the_alternate_never_fills_a_missing_window():
    x = batch(133)
    assert len(c.p.summarize(x["batch"])) == 9
    assert c.diagnostics(x, 90, 245)["type"] == "primary"
    y = batch(124)
    with pytest.raises(ValueError):
        c.p.summarize(y["batch"])
    d = c.diagnostics(y, 90, 245)
    assert d["type"] == "supplement" and d["wrong_length"] and d["bad_clock_gap"]
    assert d["tcp"]["adservice"]["slow"] == 0
    assert d["thresholds_90_110"]["adservice"] == [12, 0]
    y["batch"]["ticks"][7][1] = 80 * 10**9
    with pytest.raises(ValueError):
        c.diagnostics(y, 90, 245)


def test_backwards_tick_is_not_a_confident_route():
    x = batch(124)
    instant = x["batch"]["ticks"][0][0]
    x["batch"]["ticks"][0][1] = instant - 100
    d = c.diagnostics(x, 90, 245)
    assert d["backward_during_connect"] == 1
    assert d["tcp"]["adservice"]["clock_uncertain"] == 1
    assert a.route(["adservice"], d["tcp"]) is None
    x["batch"]["rows"].pop()
    with pytest.raises(ValueError):
        c.diagnostics(x, 90, 245)


def test_capture_instruments_the_same_connections():
    pods = [
        {
            "metadata": {"namespace": "boutique", "labels": {"app": k}},
            "spec": {"containers": [{"livenessProbe": {"grpc": {"port": v}}}]},
            "status": {"podIP": f"10.244.0.{i + 4}"},
        }
        for i, (k, v) in enumerate(c.p.fixture.PORTS.items())
    ]
    src = c.instrument(pods)
    compile(src, "meter", "exec")
    assert src.count("stream.connect(") == 1 and "ticks.append" in src
    assert "12*turn" in src and "range(12)" in src and "settimeout(1)" in src
