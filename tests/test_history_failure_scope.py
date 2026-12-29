"""No lookahead from partial batches, timestamps, or future model prose."""

import pytest

from scripts import history_failure_scope as m


def assistant(*ids):
    return {"role": "assistant", "tool_calls": [{"id": k} for k in ids]}


def tool(k):
    return {"role": "tool", "tool_call_id": k}


def test_no_partial_or_reused_batches():
    stream = [assistant("a", "b"), tool("b"), tool("a"), assistant("c"), tool("c")]
    first, last = m.completed(stream)
    assert first == stream[:3] and last == stream
    for broken in [
        stream[:2],
        stream + [assistant("c")],
        stream[:2] + stream[3:],
        stream + [tool("x")],
    ]:
        with pytest.raises(ValueError):
            list(m.completed(broken))


def test_user_only_time():
    header = {
        "role": "user",
        "content": "监控看到的用户侧情况：最近 10 秒。The current UTC timestamp in seconds is 101.",
    }
    assert m.estimate([header, dict(header, role="tool")]) == 91 * m.NS
    for data in [[], [header, header], [dict(header, content="no time")]]:
        with pytest.raises(ValueError):
            m.estimate(data)


def test_margin_and_retraction():
    old, border, unknown = [m.Row(2, i, v) for i, v in enumerate((1, 2, None), 1)]
    info = {
        "state": "check_scope",
        "monitor_5xx": 2,
        "visible_5xx": 3,
        "through_turn": 2,
        "unaccounted_min": 1,
    }
    a = m.frame(2, info, [old, border, unknown], m.MARGIN + 2)
    assert a.early == (old,) and a.visible == 3
    b = m.Frame(4, 0, (), ())
    for f in ("excess", "early"):
        assert m.changes([a, b], f) == {
            "first": 3,
            "remaining": 1,
            "retired": 1,
            "final": False,
        }


def test_paired_histories():
    output = m.review(m.collect())
    assert (
        m.h.digest(output)
        == "f769e0a589b4508bcf81e8530a624ba194ad8904b4d0b73ff4671bd2273e9646"
    )
    both = output["counts"]["formal"] + output["counts"]["pilot"]
    assert both["batches"] == 784 and not both["different_batches"]
    assert not both["not_older"] and both["marked"] == 46
    rows = output["trace"]
    assert rows["FV01-r1"]["first_refs"] == [(25, i) for i in (10, 12, 13, 14, 15, 18)]
    assert rows["FL10-r3"]["first_refs"] == [(45, i) for i in [5, *range(22, 31)]]
    assert rows["FL10-r3"]["B"]["remaining"] == 1
    assert all(not rows[s]["B"]["first"] for s in ("FL09-r2", "FV01-r2", "FL08-r1"))
