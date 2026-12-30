"""A handoff must be paired with the recorded ticket and actual measurement times."""

from copy import deepcopy

import pytest

from scripts import ticket_probe_audit as t


def raw():
    a = {
        "node": "hash",
        "rows": [
            {
                "service": "frontend",
                "container": "server",
                "mode": "none",
                "reason": "no_probe",
            }
        ],
    }
    b = deepcopy(a)
    return {
        "start": {"start": 102.125, "end": 102.4, "uid": "uid", "data": a},
        "end": {"start": 271.44, "end": 273.77, "uid": "uid", "data": b},
        "observed": 270.25,
        "projection": t.probe.compare(a, b),
    }


def test_show_measured_skew_without_assigning_a_slow_count():
    result = t.verify_pair(raw(), "uid", 100, 275)
    assert result["offsets"] == [[2.125, 2.4], [1.19, 3.52]]
    assert result["rows"][0]["slow"] is None
    assert result["interval_s"] == 170.25


@pytest.mark.parametrize(
    "field,value", [("uid", "moved"), ("start", 268), ("end", 276)]
)
def test_reversed_and_unbound_snapshots(field, value):
    x = raw()
    x["end"][field] = value
    with pytest.raises(ValueError):
        t.verify_pair(x, "uid", 100, 275)


def test_cannot_reuse_a_projection():
    x = raw()
    x["projection"][0]["slow"] = 0
    with pytest.raises(ValueError):
        t.verify_pair(x, "uid", 100, 275)
    x = raw()
    x["end"]["data"]["node"] = "different"
    with pytest.raises(ValueError):
        t.verify_pair(x, "uid", 100, 275)


def test_empty_window_and_fabricated_process():
    x = raw()
    x["observed"] = 98
    with pytest.raises(ValueError):
        t.verify_pair(x, "uid", 100, 275)
    with pytest.raises(ValueError):
        t.verify_pair(raw(), "another", 100, 275)
    assert list(t.CASES) == ["FL04", "FL09", "FL02", "FL03", "FL01"]


def test_match_user_window_and_inventory():
    view = t.verify_pair(raw(), "uid", 100, 275)
    view["rows"] += [
        {"service": x, "container": "server"} for x in t.probe.SERVICES - {"frontend"}
    ] + [{"service": "frontend", "container": "log-shipper"}]
    obs = {"seconds_basis": "since", "since": "start", "seconds": 170}
    t.link(obs, "start", view)
    for bad in [{"seconds_basis": "poll_wait"}, {"since": "other"}, {"seconds": 172}]:
        with pytest.raises(ValueError):
            t.link({**obs, **bad}, "start", view)
    with pytest.raises(ValueError):
        t.link(obs, "start", {**view, "rows": view["rows"] + [view["rows"][0]]})
    with pytest.raises(ValueError):
        t.link(obs, "start", {**view, "rows": view["rows"][2:]})
