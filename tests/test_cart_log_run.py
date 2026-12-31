from copy import deepcopy

import pytest

from scripts import cart_log_run as live

p = live.p


def dummy(skip=None):
    d = p.verified()
    prev = {}
    packet = {"plan": p.DIGEST}
    for n, name in enumerate(("first", "second")):
        task = p.stage(d["inputs"], d["order"][n], n, prev)
        records = {}
        for job, (key, arm) in task.jobs.items():
            if not n and skip == job:
                records[job] = {
                    "marks": None,
                    "issue": "exit",
                    "usage": None,
                    "time": 2.0,
                }
                continue
            case = d["inputs"][key]
            visible = case["visible"][n]
            mark = p.mark(
                {
                    "priority": "inner",
                    "located": case["expected"] if visible else "unknown",
                    "redis": "no",
                    "record": case["target"] if visible else "none",
                    "evidence": "synthetic",
                }
            )
            records[job] = {"issue": "", "time": 1.5, "usage": [5, 2, 1], "marks": mark}
            if not n:
                prev[key, arm] = mark
        packet[name] = {"seal": task.seal(), "jobs": task.jobs, "records": records}
    return packet


def test_baseline_is_not_forced_to_name_a_side():
    got = live.analyze(dummy())
    assert got["cost"]["calls"] == 48
    assert got["cost"]["tokens"] == [240, 96, 48]
    assert got["simple"]["p017d"] == ["unknown", "outer"]
    assert got["simple"]["p049"] == ["unknown", "inner"]
    assert got["score"]["original"]["filter"]["any"]["valid"] == 8
    assert got["score"]["late"]["filter"]["any"]["valid"] == 4


def test_no_replacement_of_failed_first():
    packet = dummy("001")
    got = live.analyze(packet)
    assert got["cost"] == {
        "calls": 47,
        "issues": {"exit": 1},
        "seconds": 71.0,
        "usage_present": 46,
        "tokens": [230, 92, 46],
    }
    bad = deepcopy(packet)
    bad["second"]["jobs"]["001"] = packet["first"]["jobs"]["001"]
    with pytest.raises(ValueError):
        live.unpack(bad)


def test_change_first_rejects_old_follow_up():
    packet = dummy()
    packet["first"]["records"]["001"]["marks"]["priority"] = "outer"
    with pytest.raises(ValueError):
        live.unpack(packet)
