"""References, decisions and later calls have different denominators."""

from copy import deepcopy

import pytest
from test_cart_decision import page
from test_cart_decision_review import _case, _review
from test_cart_focus_group import _REASON
from test_cart_gap_coach import COMPLETE, filtered
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_review import example

from triage import cart_retrospective as retrospective


def _result(raw):
    result = _review(raw)["retrospective"]
    assert result["distinct"] == sum(result["outcomes"].values()) == sum(result["next_logs"].values())
    return result


def test_repeated_targets_and_later_calls_are_not_multiplied_across_decisions():
    raw = _raw(page([0, 1, 2]), page([0, 1, 2], include=COMPLETE), _page(*example(_REASON, "private-0")))
    raw["tool_calls"].reverse()
    result = _result(raw)
    assert result["distinct"] == 3
    assert result["next_logs"] == {"none": 0, "same_pod": 3, "other": 0}
    assert result["outcomes"] == {"later": 1, "in_flight": 0, "unpaired": 2, "withdrawn": 0}
    a, b = result["calls"]
    assert a == {
        "call": 2,
        "decisions": [2],
        "targets": 3,
        "shown": 3,
        "available": 5,
        "bounded": False,
        "completion_terms": True,
        "limit": "same",
    }
    assert b == {
        "call": 1,
        "decisions": [2, 3],
        "targets": 3,
        "shown": 2,
        "available": 2,
        "bounded": False,
        "completion_terms": False,
        "limit": "lower",
    }


def test_do_not_count_a_pending_parallel_reply_as_a_new_action():
    raw = _raw(page([0, 1, 2]), _page(*example(_REASON, "private-0")))
    a, b, c, d, final = raw["messages"]
    a["tool_calls"].extend(c["tool_calls"])
    raw["messages"] = [a, b, {"role": "assistant", "content": "wait"}, d, final]
    result = _result(raw)
    assert result["distinct"] == 3 and result["outcomes"]["in_flight"] == 1
    assert result["next_logs"]["none"] == 3 and result["calls"] == []


def test_later_contradiction_does_not_rewrite_the_immediate_comparison():
    raw = _case()
    before = _review(raw)
    _, done = example(_REASON, "private-0")
    other = _raw(_page({**done, "session": "different"}))
    req, reply, _ = other["messages"]
    req["tool_calls"][0]["id"] = "last"
    reply["content"] = reply["content"].replace('"tool_call_id": "0"', '"tool_call_id": "last"')
    reply["tool_call_id"] = other["tool_calls"][0]["tool_call_id"] = "last"
    raw["messages"][-1:-1] = [req, reply]
    raw["tool_calls"].append(other["tool_calls"][0])
    after = _review(raw)
    assert before["decisions"] == after["decisions"]
    assert before["retrospective"]["outcomes"]["later"] == 1
    assert after["retrospective"]["outcomes"] == {"later": 0, "in_flight": 0, "unpaired": 2, "withdrawn": 1}


def test_repeat_plan_witness_then_log_reply_from_a_different_pod():
    params, text = page([3, 4, 5])
    text = text.replace(params["pod_name"], "frontend-different")
    params = {**params, "pod_name": "frontend-different"}
    raw = _raw(page([0, 1, 2]), (params, text))
    result = _result(raw)
    assert result["distinct"] == 6 and result["next_logs"] == {"other": 3, "same_pod": 0, "none": 3}
    assert not result["calls"]


def test_no_final_summary_when_archived_data_disagrees_with_any_contributing_page():
    raw = _case()
    before = deepcopy(raw)
    raw["tool_calls"][1]["result"]["data"] = "bad"
    assert "retrospective" not in _review(raw)
    assert "retrospective" in _review(before)


def test_overlapping_sources_are_one_opportunity_per_target():
    e, d = example(_REASON, "private-0")
    raw = _raw(filtered(d), filtered(d, include=COMPLETE), _page(e, d))
    a, b, c, x, q, r, final = raw["messages"]
    a["tool_calls"].extend(c["tool_calls"])
    raw["messages"] = [a, x, b, q, r, final]
    result = _result(raw)
    assert result["distinct"] == 1 and result["outcomes"]["later"] == 1
    assert len(result["calls"]) == 1 and result["calls"][0]["targets"] == 1


@pytest.mark.parametrize(
    "limit,priors,expected",
    [
        (5, {5}, "same"),
        (4, {5, 6}, "lower"),
        (6, {4, 5}, "higher"),
        (5, {4, 5}, "mixed"),
        (5, {4, 6}, "mixed"),
        (5, {None, 6}, "unknown"),
        (None, {4}, "unknown"),
    ],
)
def test_do_not_compare_all_sources_against_a_single_arbitrary_limit(limit, priors, expected):
    assert retrospective._limits(limit, priors) == expected
