"""A successful probe alone cannot establish that the intervention was observable."""

import json

import pytest

from scripts import cart_liveness_trial as t


def captured():
    return json.loads(t.PAPER.read_text(encoding="utf8"))


def test_capture_replay():
    data = captured()
    assert json.loads(t.export(data)) == data
    result = t.evaluate(data)
    assert len(result["probes"]["windows"]) == 6
    assert [p["n"] for p in result["calls"]["phases"]] == [30] * 3
    assert all(
        0 <= v["single_pair"] <= v["complete_between_polls"] <= 30
        for v in result["sensitivity"]
    )


@pytest.mark.parametrize("field", ["ordinary_ok", "before", "after", "wall_ms"])
def test_bad_time_is_not_a_success(field):
    data = captured()
    data["samples"][2][field] = False if field == "ordinary_ok" else 1
    status = t.evaluate(data)
    assert status["issues"] and not status["supported"]


@pytest.mark.parametrize("field", ["node", "epoch", "uid", "reader"])
def test_changed_target_stops(field):
    data = captured()
    snap = data["samples"][2]
    if field == "reader":
        snap["ids"][field] = "0" * 24
    else:
        snap[field] = "0" * 24
    with pytest.raises(ValueError):
        t.evaluate(data)


def test_refuse_missing_or_cross_phase_reading():
    data = captured()
    data["samples"][1], data["samples"][2] = data["samples"][2], data["samples"][1]
    with pytest.raises(ValueError):
        t.evaluate(data)
    with pytest.raises(ValueError):
        t.evaluate(
            {"calls": captured()["calls"], "samples": captured()["samples"][:-1]}
        )


def test_missing_core_read_loses_business_support():
    data = captured()
    record = next(r for r in data["calls"] if r["i"] == 71)
    record["reads"] = 0
    assert not t.evaluate(data)["supported"]
