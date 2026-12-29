import pytest

from scripts import log_retry_live as live


def info(calls):
    return {
        "calls": calls,
        "seconds": 720,
        "outside_budget": [],
        "submitted": False,
        "timeout": True,
    }


def test_no_opportunity_is_unknown_not_a_success():
    marks = live.changes(info([]))
    assert marks["initial"] is marks["first_repeat"] is marks["ok_after"] is None


def test_switch_after_gap_is_a_server_sequence():
    data = info(
        [
            {
                "tool": "logs",
                "n": 1,
                "wire": 1,
                "pod": 1,
                "at_ms": 100,
                "duration_ms": 60,
                "state": "missing",
                "container": False,
            },
            {
                "tool": "logs",
                "n": 2,
                "wire": 2,
                "pod": 2,
                "at_ms": 180,
                "duration_ms": 10,
                "state": "ok",
                "container": False,
            },
            {
                "tool": "logs",
                "n": 3,
                "wire": 3,
                "pod": 1,
                "at_ms": 250,
                "duration_ms": 40,
                "state": "missing",
                "container": True,
            },
        ]
    )
    marks = live.changes(data)
    assert marks["ok_after"] == 1 and marks["switched"] == 1
    assert marks["initial"] == 1 and marks["first_repeat"] == 3
    assert marks["repeat_gaps_ms"] == [90]
    assert marks["timeout"] and not marks["submitted"]


def test_six_timeouts_cannot_disappear_from_grade_denominator():
    states = dict.fromkeys(live.grade.identities(), "timeout")
    data = {
        "echo": dict.fromkeys(live.grade.ARMS, True),
        "release": live.CLOSED.copy(),
        "judgment": {"papers": states, "grade": {}, "grade_timeout": [], "grade_ms": 0},
        "scenes": {
            case: {
                "workers": {k: info([]) for k in "ABC"},
                "wait": 600,
                "same": 0,
                "common": 0,
            }
            for case in live.grade.CASES
        },
    }
    for run in live.summarize(data)["per_read"]:
        assert all(
            v["n"] == 2 and v["success"] == v["graded"] == 0 for v in run.values()
        )
    data["release"]["temporary_nodes"] = 1
    with pytest.raises(ValueError):
        live.summarize(data)
