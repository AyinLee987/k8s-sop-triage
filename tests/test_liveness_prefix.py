import pytest

from scripts import liveness_prefix as lp


def timings(breaks):
    result = []
    t = 0
    for i in range(1, 10):
        result.append({"began": t, "encoded": t + 1})
        t += 1 + breaks.get(i, 0)
    return result


def test_conservative_boundary():
    assert lp.boundary(timings({6: 7 * lp.SECOND})) == (6, 7000)
    assert lp.boundary(timings({4: 6 * lp.SECOND, 8: 8 * lp.SECOND})) == (8, 8000)
    for gaps in ({}, {3: 6 * lp.SECOND, 7: 3 * lp.SECOND}, {5: 10 * lp.SECOND, 8: -2}):
        with pytest.raises(ValueError):
            lp.boundary(timings(gaps))


def test_only_valid_slow_counts_are_supplied():
    row = {
        "service": "frontend",
        "container": "server",
        "mode": "httpGet",
        "status": "ok",
        "success": 8,
        "failed": 0,
        "unknown": 0,
        "slow": 7,
    }
    probe = {"rows": [row, dict(row, failed=1, status="failed")]}
    assert lp.panels(probe, "A") == []
    b = lp.panels(probe, "B")
    c = lp.panels(probe, "C")
    assert [r.pop("慢次数") for r in c] == [7, None]
    assert b == c and [v["号"] for v in b] == [101, 102]
    assert lp.s.audit.route.choose([row], "slow") == ["frontend"]
    assert lp.s.audit.route.choose([row], "failed") == []


def test_prompt_discards_answer_instructions():
    data = lp.ticket(
        "用户反馈：slow\n监控看到的用户侧情况：slow too\n\nother material\n工单用户采样的起点 now，跨度见工单。",
        {},
    )
    assert data["监控"] == "slow too" and "other material" not in lp.h.encode(data)
    with pytest.raises(ValueError):
        lp.ticket("用户反馈：slow\n监控看到的用户侧情况：slow too\n\n", {})
