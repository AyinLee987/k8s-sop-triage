import pytest

from scripts import outer_review_activity as a


def test_account_for_rejected_answers_but_never_admit_their_tools():
    events = [
        {"type": "item.completed", "item": {"type": "tool_call", "tool": v}}
        for v in ["request_user_input_async", "sleep", "sleep", "private-name"]
    ] + [
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 10, "output_tokens": 3, "cached_input_tokens": 2},
        }
    ]
    excluded = {"time": 62, "issue": "events", "usage": None}
    item = a.audit(events, excluded)
    assert item == {
        "first_tool": "request_user_input_async",
        "calls": {"request_user_input_async": 1, "sleep": 2, "other": 1},
        "usage": [10, 3, 2],
    }
    assert a.totals(
        {"001": item}, {"jobs": {"001": ["t027", "B"]}, "records": {"001": excluded}}
    )["excluded"]["tokens"] == [10, 3, 2]
    with pytest.raises(ValueError):
        a.audit(events, {**excluded, "issue": ""})


def test_no_implicit_zero_usage_for_timeouts():
    assert a.audit([], {"usage": None, "issue": "exit"})["usage"] is None
    with pytest.raises(ValueError):
        a.audit([], {"usage": [0, 0, 0], "issue": ""})
