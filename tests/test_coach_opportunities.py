"""Whole decision prefixes from invented histories. No batch, grades or live commands."""

from copy import deepcopy

import pytest
from test_log_arguments import trace
from test_query_arguments_history import _control, _history, _messages
from test_table_columns import _service
from test_trajectory_cost import result

from scripts import tool_coach_replay
from scripts.coach_opportunities import Boundary, freeze, limits


def _ok():
    return _control("table", rows=1)


def _screen(raw):
    original = deepcopy(raw)
    replay = tool_coach_replay.review(raw, query_arguments=True)
    rows = replay["rows"] + replay["query_arguments"]["rows"]
    frozen = freeze(raw["messages"], rows)
    assert original == raw
    assert isinstance(frozen, tuple) and len(frozen) == replay["turns"]
    assert frozen[0] == Boundary(0, 0, False, False)
    assert frozen[-1].sent == frozen[-1].received == replay["requests"]
    assert all(type(b.opportunity) is bool and type(b.hint) is bool for b in frozen)
    return frozen


def test_shared_turn_count_removes_the_longer_runs_extra_preview():
    short = _screen(_history([_ok()], [_ok()]))
    long = _screen(_history([_ok()], ["jq"], [_ok()]))
    assert long[2] == Boundary(2, 2, True, True)
    assert long[:2] == short[:2] and not any(b.hint for b in short)
    expected = {
        "all": (4, 3),
        "before_final": (3, 2),
        "turns": (2, 2),
        "both_caps": (2, 2),
        "exact": (2, 2),
    }
    assert limits(long, short) == expected
    assert limits(short, long) == {key: pair[::-1] for key, pair in expected.items()}


@pytest.mark.parametrize("batch,cap", [(2, 2), (3, 1)])
def test_total_request_budget_includes_or_excludes_the_entire_parallel_batch(batch, cap):
    short = _screen(_history([_ok()], [_ok()]))
    # Request 1 is eligible in both cases, but request 3 would exceed the peer's total budget.
    burst = _screen(_history(["jq", *[_ok() for _ in range(batch - 1)]], [_ok()]))
    assert burst[1] == Boundary(batch, batch, True, True)
    cuts = limits(short, burst)
    assert cuts["turns"] == (2, 2) and cuts["both_caps"] == (cap, cap)
    assert cuts["exact"] == (0, 0)


def test_delayed_error_never_moves_back_to_the_issue_turn_or_a_partial_poll():
    raw = _history(["jq", _ok()], [_ok()], [_ok()])
    immediate = _screen(raw)
    messages = raw["messages"]
    _, delayed = _messages(raw, 0)
    messages.remove(delayed)
    messages.insert(-1, delayed)
    late = _screen(raw)
    assert late[1:] == (
        Boundary(2, 1, True, False),
        Boundary(3, 2, True, False),
        Boundary(4, 4, True, True),
    )
    cuts = limits(immediate, late)
    assert cuts["before_final"] == cuts["both_caps"] == (3, 3)
    assert cuts["exact"] == (0, 0)


def test_exact_counts_can_reconverge_and_the_latest_matching_boundary_wins():
    left = _screen(_history([_ok()], [_ok()], [_ok(), _ok()], [_ok()]))
    right = _screen(_history([_ok()], [_ok(), _ok()], [_ok()], [_ok()]))
    assert left[1] == right[1] and left[2] != right[2] and left[3] == right[3]
    assert limits(left, right)["exact"] == (4, 4)


def test_multiple_policies_and_concurrent_replies_share_one_final_opportunity():
    raw = _history([_service(), "table", "jq"])
    raw["tool_calls"].reverse()
    single = _screen(raw)
    assert single[1:] == (Boundary(3, 3, True, True),)
    cuts = limits(single, single)
    assert cuts["all"] == (2, 2) and cuts["before_final"] == (1, 1)
    assert cuts["exact"] == (0, 0)


def test_opportunity_comes_from_fresh_bound_replies_even_without_a_reply_name():
    raw = trace()
    raw["prompt_version"] = "v4"
    assert all("name" not in m for m in raw["messages"] if m["role"] == "tool")
    assert _screen(raw)[1:] == (Boundary(1, 1, True, True), Boundary(2, 2, True, False))


def test_an_unrelated_tool_does_not_create_another_opportunity():
    raw = _history(["jq"], [result(name="fetch_skill", params={})])
    assert _screen(raw)[1:] == (Boundary(1, 1, True, True), Boundary(2, 2, False, False))


def test_user_interruption_ends_the_trailing_reply_group():
    raw = _history(["jq"])
    raw["messages"].insert(-1, {"role": "user", "content": "continue"})
    assert _screen(raw)[-1] == Boundary(1, 1, False, False)


@pytest.mark.parametrize("damage", ["early", "late", "wrong_request", "missing_reply"])
def test_reject_unbound_hints_and_incomplete_timelines(damage):
    raw = _history(["jq"], [_ok()])
    replay = tool_coach_replay.review(raw, query_arguments=True)
    (row,) = replay["query_arguments"]["rows"]
    if damage == "missing_reply":
        raw["messages"].remove(_messages(raw, 1)[1])
    elif damage == "wrong_request":
        row["issued"] = 2
    else:
        row["visible_from"] = 1 if damage == "early" else 3
    with pytest.raises(ValueError):
        freeze(raw["messages"], [row])
