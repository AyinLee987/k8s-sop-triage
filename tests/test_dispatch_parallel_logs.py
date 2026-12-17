"""Dispatch uses an all-pages rule and never repeats the intrinsic warning."""

import json
from copy import deepcopy

import pytest
from test_log_retry_order import _history
from test_log_stages import POD, TERM

from triage import dispatch_review, log_retry


def _pending(*prior, options=None, reverse=False):
    messages, _ = _history(*prior, options or {"exclude_filter": None})
    elements = messages[: 2 * len(prior)]
    batch = {"role": "assistant", "tool_calls": [m["tool_calls"][0] for m in elements[::2]]}
    replies = elements[1::2]
    return [batch, *(reversed(replies) if reverse else replies), messages[len(elements)]]


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("count", [2, 3, 6])
def test_dispatch_requires_all_prior_pages_without_summing_prior_counts(reverse, count):
    messages = _pending(
        *({"total": 100 + i * 31, "matched": 0 if i % 2 else 25} for i in range(count)), reverse=reverse
    )
    snapshot = deepcopy(messages)
    review = dispatch_review.plan(messages)
    assert review.state == "ready" and review.turn == 2 and messages == snapshot
    (notice,) = review.items
    assert notice.params is None
    row = notice.summary
    assert row["reason"] == "parallel_zero" and row["category"] == "log_retry"
    assert row["issued"] == count + 1 and row["position"] == 1 and row["prior"] == list(range(1, count + 1))
    assert "逐份" in row["advice"] and "新日志" in row["advice"] and f"{count} 份" in row["advice"]
    assert review == dispatch_review.plan(tuple(messages), static_checks=True)
    for private in (POD, TERM, "2025-", "boutique", "no_data", "tool_call_id"):
        assert private not in repr(review)
    indices = {r["id"]: int(r["id"]) + 1 for m in messages for r in m.get("tool_calls", [])}
    assert log_retry.scan(messages, indices)["decisions"][-1]["state"] == "parallel"


@pytest.mark.parametrize(
    "change", [{"filter": "other"}, {"excluded": 17}, {"end_time": "2025-12-31T23:59:58.5Z"}]
)
def test_one_potentially_productive_predecessor_is_enough_to_abstain(change):
    review = dispatch_review.plan(_pending({}, change, {}))
    assert review.state == "ready" and not review.items


def test_intrinsic_conflict_takes_priority_and_the_parallel_basis_survives():
    result = dispatch_review.plan(_pending({}, {}, options={"exclude_filter": TERM}))
    (row,) = result.summary()["items"]
    assert row["reason"] == "filter_conflict" and row["category"] == "log_filter"
    assert row["prior"] == [1, 2]


def test_parallel_evidence_cannot_authorize_a_quote_only_repair():
    messages = _pending({}, {"matched": 0})
    fn = messages[-1]["tool_calls"][0]["function"]
    stamp = json.loads(fn["arguments"])["end_time"]
    fn["arguments"] = fn["arguments"].replace(json.dumps(stamp), stamp)
    (item,) = dispatch_review.plan(messages).items
    assert item.params is None and item.summary["reason"] == "check_repaired"
    assert item.summary["field"] == "end_time" and item.summary["prior"] == [1, 2]
    assert "逐份" in item.summary["advice"] and stamp not in repr(item)


def test_siblings_receive_separate_decisions_and_same_basis():
    messages = _pending({}, {"matched": 0})
    other = deepcopy(messages[-1]["tool_calls"][0])
    other["id"] = "another"
    fn = other["function"]
    fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), "filter": None})
    messages[-1]["tool_calls"].insert(0, other)
    result = dispatch_review.plan(messages)
    assert result.state == "ready" and result.batch_size == 2
    (row,) = result.summary()["items"]
    assert row["position"] == 2 and row["prior"] == [1, 2] and row["reason"] == "parallel_zero"
