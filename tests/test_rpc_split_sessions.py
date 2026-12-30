import json
from copy import deepcopy

import pytest

from scripts import rpc_split_sessions as s


def pages():
    metric = {
        "total": {"n": 50, "median_ms": 600, "slow": 50},
        "before": {"n": 50, "median_ms": 595, "slow": 50},
        "catalog": {"n": 50, "median_ms": 3, "slow": 0},
        "after": {"n": 50, "median_ms": 2, "slow": 0},
    }
    windows = {
        w: {
            s.TARGET: {
                "fast": 12,
                "slow": 0,
                "unknown": 0,
                "connect_median_ms": 1,
                "rtt_median_ms": 1,
            }
        }
        for w in ("healthy", "incident")
    }
    return {
        case: {
            "initial": {"工单": "工单样例" + str(i)},
            "timing": deepcopy(metric),
            "tcp": deepcopy(windows),
            "digest": "private",
            "modes": {"planned": 300},
            "route": [s.TARGET, "service"],
        }
        for i, case in enumerate(s.audit.CASES)
    }


def sample(tool="total"):
    return {
        "tool": tool,
        "side": "path",
        "part": "undecided",
        "parallel": "cartservice",
        "evidence": "一项读数",
    }


def test_isolated_pages():
    p = pages()["H02"]
    assert s.read_tool(p, "none") == {"返回": "无回查"}
    assert s.read_tool(p, "total")["读数"] == {"total": p["timing"]["total"]}
    assert s.read_tool(p, "split")["读数"] == p["timing"]
    tcp = s.read_tool(p, "tcp")
    assert tcp["healthy"] == p["tcp"]["healthy"][s.TARGET]
    tcp["healthy"]["slow"] = 42
    assert p["tcp"]["healthy"][s.TARGET]["slow"] == 0
    with pytest.raises(ValueError):
        s.read_tool(p, "invalid")


def test_controls_unchanged_and_locked():
    data = pages()
    assert s.lock(data) == s.lock(dict(data))
    plan = s.register(data)
    assert plan.model == "gpt-6.2-sol" and len(plan.jobs) == 8
    assert all(x[1] == "1" for x in list(plan.jobs.values())[:4])
    assert len(set(plan.prompts.values())) == 4
    registered = {tuple(v): sample() for v in plan.jobs.values()}
    branches, reads = s.branches(data, registered)
    assert len(branches.jobs) == 32 and len(reads) == 8
    for r in reads:
        assert r["requested"] == "total"
        assert r["branches"]["total"] == r["returned"]
    for j, (k, i, m) in branches.jobs.items():
        sent = branches.prompts[j]
        assert all(
            key not in sent for key in ("private", "planned", "digest", "route", k)
        )
        ctx = json.loads(sent.split("\n")[-1])
        assert ctx["已登记"] == registered[k, i]
        assert ctx["工单记录"] == data[k]["initial"]
        assert ctx["实际回查"] == s.read_tool(data[k], m)
    saved = s.lock(data)
    saved["pages"]["H01"]["initial"]["工单"] = "changed"
    assert saved != s.lock(saved["pages"])


def test_measurement_missing_is_not_a_blank_rerun():
    data = pages()
    d = data["H01"]
    d["timing"] = None
    d["tcp"]["incident"] = None
    f = {("H01", "1"): sample("tcp")}
    branches, reads = s.branches(data, f)
    assert list(branches.jobs.values()) == [["H01", "1", "none"]]
    assert reads[0]["returned"] is None
    assert s.read_tool(d, "total") is None
    assert s.read_tool(d, "split") is None
    assert s.observation(d, sample(), "tcp") is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("side", "other"),
        ("part", "auth"),
        ("parallel", s.TARGET),
        ("tool", "empty"),
        ("evidence", " "),
    ],
)
def test_unregistered_answers_fail(field, value):
    with pytest.raises(ValueError):
        s.record({**sample(), field: value}, True)


def test_judge_reads_only_what_answer_saw():
    data = pages()
    base = sample("tcp")
    revised = {k: v for k, v in sample().items() if k != "tool"}
    rev = s.judgments(data, {("H03", "1"): base}, {("H03", "1", "total"): revised})
    assert rev.model == "gpt-6.3-astra" and len(rev.jobs) == 2
    for j, (_, _, arm) in rev.jobs.items():
        view = json.loads(rev.prompts[j].split("\n")[-1])
        assert view["交接单"] == revised
        assert ("实际回查" in view) == (arm == "total")
        assert "已登记" not in view
        assert "H03" not in rev.prompts[j]
    result = {"support": "partial", "conflict": "no", "note": "未见"}
    marks = rev.decode("001", result)
    assert "note" not in marks and marks["sha"] == s.h.digest(result)


@pytest.mark.parametrize(
    "bad",
    [
        "H01",
        "sop-fresh-test",
        "netem",
        "/var/run/timing",
        "gpt-6.2-sol",
        "rpc_split",
        "20261232804",
    ],
)
def test_hidden_markers(bad):
    with pytest.raises(ValueError):
        s.clean(bad)
