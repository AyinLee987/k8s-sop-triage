"""Plan several new log pages under one cap, without sending queries or naming requests."""

import json
from copy import deepcopy

import pytest
from test_cart_focus_group import _REASON
from test_cart_gap_coach import COMPLETE, filtered, prefix, together
from test_cart_rpc_review import example

from triage import cart_decision


def page(keys, **kwargs):
    return filtered(*(example(_REASON, "private-" + str(k))[1] for k in keys), **kwargs)


def test_collapse_the_same_follow_up_across_distinct_initial_filters():
    messages = together(page([0, 1, 2]), page([0, 1, 2], include=COMPLETE))
    original = deepcopy(messages)
    result = cart_decision.preview(messages, budget=4)
    assert result.summary == {
        "decision": 2,
        "positions": 6,
        "targets": 3,
        "candidates": 6,
        "duplicates": 3,
        "prior": 0,
        "redundant": 0,
        "selected": 3,
        "covered": 3,
        "pending": 0,
    }
    assert all(q.issued == 1 and q.params["limit"] == 3 for q in result.queries)
    for budget in range(5):
        plan = cart_decision.preview(messages, budget=budget)
        assert plan.queries == result.queries[:budget]
        assert plan.summary["covered"] == min(budget, 3)
        assert plan.summary["pending"] == max(3 - budget, 0)
        assert "private" not in repr(plan) and "filter" not in json.dumps(plan.summary)
    assert messages == original


def test_prefer_a_group_with_more_uncovered_targets_without_merging_across_pages():
    messages = together(page([0, 1, 2]), page([0, 1, 3, 4, 5, 6]))
    choices = cart_decision.preview(messages, budget=2)
    assert [d.completion_lines for d in choices.queries] == [(1, 2), (3, 4)]
    assert all(q.issued == 2 and q.params["limit"] == 6 for q in choices.queries)
    assert choices.summary["targets"] == 7 and choices.summary["covered"] == 4
    full = cart_decision.preview(messages, budget=6)
    assert full.summary["selected"] == 4 and full.summary["covered"] == 7
    assert full.summary["redundant"] == 2 and full.summary["duplicates"] == 0


@pytest.mark.parametrize("pending", [True, False])
def test_already_sent_equivalent_parameters_are_not_proposed_again(pending):
    msg = prefix(page([0, 1, 2]))
    proposal = cart_decision.preview(msg, budget=1).queries[0]
    old = {
        "id": "pending",
        "function": {
            "name": "fetch_pod_logs",
            "arguments": json.dumps(dict(reversed(proposal.params.items()))),
        },
    }
    history = [{"role": "assistant", "tool_calls": [old]}]
    if not pending:
        history.append(
            {
                "role": "tool",
                "name": "fetch_pod_logs",
                "tool_call_id": "pending",
                "status": "error",
                "content": "failed",
            }
        )
    plan = cart_decision.preview(history + msg, budget=3)
    assert plan.summary["prior"] == 1 and plan.summary["covered"] == 2
    assert plan.summary["decision"] == 3 and plan.summary["pending"] == 1
    assert [q.completion_lines for q in plan.queries] == [(2,), (3,)]


def test_visible_with_too_small_a_cap_is_distinct_from_no_note():
    plan = cart_decision.preview(prefix(page([0, 1])), budget=4)
    assert plan.summary["candidates"] == 0 and plan.summary["pending"] == 2 and plan.queries == ()
    assert not cart_decision.preview([], budget=4)
    assert not cart_decision.preview(
        prefix(page([0, 1])) + [{"role": "assistant", "content": "stop"}], budget=4
    )


@pytest.mark.parametrize("budget", [-1, 0.0, False, True, None, "3"])
def test_strict_budget(budget):
    assert not cart_decision.preview(prefix(page([0, 1, 2])), budget=budget)
