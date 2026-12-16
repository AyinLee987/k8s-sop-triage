"""Pending assistant batches only. All tool inputs, replies and identities are synthetic."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import SECOND, _bad, _prefix
from test_endpoint_query import query
from test_log_arguments import broken
from test_log_filter_dispatch import _batch, _request
from test_log_filter_guard import CONFLICT
from test_log_retry_order import _history
from test_log_stages import POD, TERM

from triage import dispatch_review as review


@pytest.mark.parametrize("prefix", [None, [], {}, "private", [None], [{"role": "tool"}], [{"role": "user"}]])
def test_invalid_is_distinct_from_a_final_answer_or_a_quiet_batch(prefix):
    assert review.plan(prefix) == review.Review("invalid")
    assert review.plan([{"role": "assistant", "content": "done"}]) == review.Review("empty", 1)
    assert review.plan([_batch(_request(1, name="other"))]) == review.Review("ready", 1, 1)


def _pending(**changes):
    messages, _ = _history({}, {"exclude_filter": None, **changes})
    return messages[:3]


def test_log_retry_only_claims_zero_on_the_previous_snapshot():
    messages = _pending()
    before = deepcopy(messages)
    result = review.plan(messages)
    assert before == messages and result == review.plan(tuple(messages))
    assert (result.state, result.turn, result.batch_size) == ("ready", 2, 1)
    (notice,) = result.items
    row = notice.summary
    assert row["issued"] == 2 and row["position"] == 1 and row["prior"] == [1]
    assert row["action"] == "verify" and notice.params is None
    assert row["category"] == "log_retry" and row["reason"] == "time_subset"
    assert "上次快照" in row["advice"]
    for token in (POD, TERM, "2025-", "boutique", "no_data", "tool_call"):
        assert token not in repr(result) + json.dumps(result.summary(), ensure_ascii=False)


@pytest.mark.parametrize("change", [{"filter": None}, {"pod_name": "frontend-another"}, {"filter": "unused"}])
def test_a_different_target_or_positive_upper_bound_is_not_a_retry_warning(change):
    result = review.plan(_pending(**change))
    assert result.state == "ready" and not result.items


def test_a_provable_contradiction_subsumes_a_zero_upper_bound():
    prefix = _pending(exclude_filter=TERM)
    (notice,) = review.plan(prefix).items
    assert notice.summary["category"] == "log_filter"
    assert notice.summary["reason"] == "filter_conflict"
    assert notice.summary["prior"] == [1] and notice.params is None
    prefix[1]["content"] = "unverified"
    (standalone,) = review.plan(prefix).items
    assert standalone.summary == {**notice.summary, "prior": []}


def test_a_quote_will_not_help_an_impossible_request():
    prefix = [_batch(_request(1, broken(CONFLICT, "filter")))]
    (notice,) = review.plan(prefix).items
    assert notice.summary["category"] == "log_filter" and notice.summary["reason"] == "quote_conflict"
    assert "双引号" in notice.summary["advice"] and notice.params is None


@pytest.mark.parametrize("part", ["earlier", "pending", "function", "reply"])
@pytest.mark.parametrize(
    "alias", ["tool_call_id", "params", "result", "tool_name", "tool_coach_hint", "images", "data"]
)
def test_a_conflicting_identity_or_payload_invalidates_the_whole_batch(part, alias):
    first, reply, last = _pending()
    current = last["tool_calls"][0]
    last["tool_calls"].insert(0, _request(99))
    prefix = [first, reply, last]
    assert len(review.plan(prefix).items) == 2
    target = {
        "earlier": first["tool_calls"][0],
        "pending": current,
        "function": current["function"],
        "reply": reply,
    }[part]
    target[alias] = "private-conflict"
    assert review.plan(prefix) == review.Review("invalid")


@pytest.mark.parametrize(
    "change", ["gap", "old_id", "missing", "twice", "two_arguments", "decoded", "sibling", "not_pending"]
)
def test_invalid_chronology_and_ambiguous_batches_never_publish_partial_advice(change):
    _first, reply, last = prefix = _pending()
    req = last["tool_calls"][0]
    if change == "gap":
        prefix.insert(1, {"role": "user", "content": "other"})
    elif change == "old_id":
        req["id"] = reply["tool_call_id"]
    elif change == "missing":
        prefix.pop(1)
    elif change == "twice":
        prefix.insert(1, reply)
    elif change == "two_arguments":
        req["arguments"] = "other"
    elif change == "decoded":
        req["function"]["arguments"] = {}
    elif change == "sibling":
        last["tool_calls"].append(deepcopy(req))
    else:
        prefix.pop()
    assert review.plan(prefix) == review.Review("invalid")


@pytest.mark.parametrize("namespace", [None, "", "other"])
def test_do_not_preview_outside_the_boutique_study(namespace):
    left, right = _bad(), query(SECOND)
    for call in (left, right):
        result = call["result"]
        result["params"]["namespace"] = namespace
        data = json.loads(result["data"])
        data["scope"]["namespace"] = namespace
        result["data"] = json.dumps(data)
    prefix, _ = _prefix([left], [right])
    assert review.plan(prefix) == review.Review("ready", 2, 1)
