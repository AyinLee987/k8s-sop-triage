from copy import deepcopy

import pytest

from scripts import cart_history_run as r


def sample():
    d, task = r.t.verified()
    rows = {}
    for j, (k, a) in task.jobs.items():
        priority = "outer" if a[0] == "N" else d["rules"][k][a[0]][0]
        mark = r.p.mark(
            {
                "priority": priority,
                "located": "unknown",
                "redis": "no",
                "record": "none",
                "evidence": "synthetic",
            }
        )
        rows[j] = {"issue": "", "marks": mark, "time": 0.9, "usage": [100, 10, 70]}
    return {
        "input": r.t.DIGEST,
        "part": {"seal": d["seal"], "jobs": task.jobs, "records": rows},
    }


def test_last_rule_has_both_directions():
    out = r.analyze(sample())
    assert out["cost"]["tokens"] == [4800, 480, 3360]
    d = out["results"]
    assert d["stable_matches"]
    assert d["changes"] == {"same": 2, "loss": 6}
    assert d["followed_from"] == {"outer": 3, "inner": 3}
    assert [d["totals"][k][0]["correct"] for k in "FXN"] == [7, 1, 4]
    assert d["totals"]["F"][0]["median"] == 6


def test_invalid_response_is_not_a_vote():
    packet = sample()
    part = packet["part"]
    j = next(j for j, data in part["jobs"].items() if data == ["p020d", "X1"])
    part["records"][j].update(issue="content", marks=None)
    d = r.analyze(packet)
    assert d["cost"]["issues"] == {"content": 1}
    assert d["results"]["changes"] == {"same": 2, "loss": 5, "missing": 1}
    assert d["results"]["rows"]["p020d"]["matches_flip"] is None
    broken = deepcopy(packet)
    broken["part"]["seal"] = {}
    with pytest.raises(ValueError):
        r.decode(broken)


def test_unsupported_not_conflated_with_direction():
    packet = sample()
    part = packet["part"]
    j = next(j for j, data in part["jobs"].items() if data == ["p052", "F2"])
    part["records"][j]["marks"].update(located="inner", priority="outer", redis="yes")
    item = r.analyze(packet)["results"]["rows"]["p052"]
    assert item["paired"] == "unstable"
    assert item["errors"]["F2"] == ["unsupported", "redis"]
