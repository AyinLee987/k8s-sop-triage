import pytest

from scripts import checkout_clock_stop as stop


def test_real_negative_interval_is_not_corrected():
    report = stop.evaluate(stop.get(stop.SOURCE))
    assert [len(r["step_ns"]) for r in report] == [2] * 4
    assert all(-830_000_000 < n < -780_000_000 for r in report for n in r["step_ns"])
    assert not any(r["anomalies"] for r in report[:3])
    assert all(
        0 < r["outside_ns"][0] <= r["outside_ns"][1] < 2_000_000 for r in report[:3]
    )
    assert report[-1]["anomalies"] == [
        {"seq": 5, "rpc_ns": 188147689, "paid_ns": -626320001}
    ]


def test_a_silent_repair_cannot_reproduce_the_stop():
    data = stop.get(stop.SOURCE)
    t = data["stopped"]["markers"][5]
    t[1:] = [t[0] + 180_000_000, t[0] + 185_000_000]
    with pytest.raises(ValueError):
        stop.evaluate(data)
