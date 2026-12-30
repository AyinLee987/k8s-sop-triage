"""No cluster or private files needed for the six-case audit tests."""

import pytest

from scripts import selective_probe_audit as s


def baseline():
    data = {
        "node": "x",
        "rows": [
            {
                "service": service,
                "container": "worker",
                "mode": "none",
                "reason": "no_probe",
            }
            for service in sorted(s.audit.probe.SERVICES)
        ],
    }
    return {
        "start": {"start": 0, "end": 1, "uid": "a", "data": data},
        "end": {"start": 166, "end": 167, "uid": "a", "data": data},
        "projection": s.audit.probe.compare(data, data),
    }


def test_control_identity_clock_and_projection_are_fixed():
    r = baseline()
    x = s.pre_window(r, "a", 0, 169)
    assert x["interval_s"] == 165
    assert s.choose(x) == {"failed": [], "slow": []}
    for uid, first, last in (("b", 0, 169), ("a", 1, 169), ("a", 0, 165)):
        with pytest.raises(ValueError):
            s.pre_window(r, uid, first, last)
    with pytest.raises(ValueError):
        s.pre_window({**r, "projection": r["projection"][1:]}, "a", 0, 169)
    r["end"]["start"] = 165.9
    with pytest.raises(ValueError):
        s.pre_window(r, "a", 0, 169)


def test_scale_zero_is_not_a_missing_row_in_the_other_five_scenes():
    obs = {"since": "start", "seconds_basis": "since", "seconds": 165}
    rows = baseline()["projection"]
    view = {"rows": rows, "interval_s": 165, "offsets": [[0, 1], [0, 1]]}
    s.audit.link(obs, "start", view)
    with pytest.raises(ValueError):
        s.audit.link(obs, "start", view, absent={"adservice"})
    view["rows"] = [v for v in rows if v["service"] != "adservice"]
    s.audit.link(obs, "start", view, absent={"adservice"})
    with pytest.raises(ValueError):
        s.audit.link(obs, "start", view)


def test_slow_and_failed_are_distinct_routes_that_can_name_multiple_services():
    row = {
        "service": "paymentservice",
        "status": "ok",
        "success": 5,
        "failed": 0,
        "slow": 4,
        "unknown": 0,
    }
    assert s.choose({"rows": [row]}) == {"failed": [], "slow": ["paymentservice"]}
    assert not s.choose({"rows": [{**row, "slow": 3, "success": 3}]})["slow"]
    fail = {"service": "frontend", "status": "failed", "failed": 1}
    assert s.choose({"rows": [row, fail]}) == {
        "failed": ["frontend"],
        "slow": ["frontend", "paymentservice"],
    }
    assert not set(s.CASES) & set(s.audit.CASES)
