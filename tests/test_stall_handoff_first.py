import pytest

from scripts import stall_handoff_first as a


def test_error_and_request_for_more_evidence():
    data = a.verified()
    d = data["result"]
    assert d["errors"] == d["once"] == ["13"] and d["stable"] == []
    assert not d["advance"]
    assert d["table"]["29"]["marks"] == [None, None]
    assert d["cost"]["issues"] == {"events": 2}
    assert [v["excluded"] for v in d["table"]["13"]["marks"]] == ["none", "redis"]
    assert d["totals"]["redis"]["correct_check"] == 0
    assert d["totals"]["redis"]["holds"] == 8
    assert d["totals"]["normal"]["normal"] == 8


def mark(check="cart", confirmed="unknown", excluded="none"):
    return {"check": check, "confirmed": confirmed, "excluded": excluded}


def test_first_pick_is_separate():
    assert not a.score(mark(), "redis")["any"]
    assert a.score(mark(), "cart")["correct_check"]
    assert not a.score(mark(), "cart")["overconfident_first"]
    guessed = a.score(mark(confirmed="cart"), "cart")
    assert guessed["lucky"] and not guessed["any"] and guessed["overconfident_first"]
    healthy = a.score(mark(), "normal")
    assert not healthy["any"] and healthy["healthy_check"]


def test_explicit_errors():
    assert a.score(mark(confirmed="redis"), "normal")["false_owner"]
    assert a.score(mark(confirmed="normal"), "cart")["missed"]
    assert a.score(mark(excluded="redis"), "redis")["excluded_actual"]
    assert a.score(mark(confirmed="cart"), "redis")["wrong_owner"]
    assert a.score(mark(confirmed="path"), "redis")["wrong_owner"]
    assert a.score(mark(confirmed="redis", excluded="redis"), "redis")["inconsistent"]


def test_no_filling_missing_sessions():
    d = a.t.verified()
    task = a.t.stage(d["tickets"], d["front"])
    part = {
        "jobs": task.jobs,
        "seal": task.seal(),
        "records": {
            j: {"marks": None, "issue": "events", "time": 10, "usage": None}
            for j in task.jobs
        },
    }
    result = a.summarize(part)
    assert not result["advance"] and not result["errors"]
    assert result["cost"]["issues"] == {"events": 24}
    with pytest.raises(ValueError):
        a.summarize({**part, "jobs": {}})
