"""One same-page quote pair per visible request, no archive lookup from the planner."""

from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw
from test_cart_request_review import messages
from test_cart_rpc_review import example
from test_quote_inquiry import FAILURE
from test_visible_failures import CODE, REQ

from scripts import quote_targets_replay as replay
from triage import quote_inquiry, quote_targets


def pair(n):
    return example(FAILURE, f"private-{n}")


def plan(*pages):
    prefix = messages(*pages)
    before = deepcopy(prefix)
    result = quote_targets.fresh(prefix)
    assert prefix == before and "private" not in repr(result)
    return result


@pytest.mark.parametrize("count", [1, 2, 8, 38, 64])
def test_same_error_does_not_merge_distinct_requests(count):
    items = [pair(n) for n in range(count)]
    page = _page(*(r[0] for r in items), *(r[1] for r in items), omitted=19)
    (group,) = plan(page)
    assert group.decision == 2 and group.issued == 1
    assert group.targets == tuple(
        quote_inquiry.Target(f"private-{i}", 1 + i, 1 + i + count) for i in range(count)
    )
    assert (quote_inquiry.target(messages(page)) is not None) == (count == 1)


def test_only_the_first_complete_caller_pair_triggers_the_lookup():
    x, y = pair(1)
    a, b = pair(2)
    assert not plan(_page(x), _page(y))
    assert not plan(_page(x, y), _page(x, y))
    (group,) = plan(_page(y), _page(x, y, x, y))
    assert (group.decision, group.issued) == (3, 2)
    assert group.targets == (quote_inquiry.Target("private-1", 1, 2),)
    (group,) = plan(_page(x, y), _page(x, y, a, b))
    assert group.targets == (quote_inquiry.Target("private-2", 3, 4),)


def test_parallel_pages_are_ordered_by_issue_and_share_one_identifier_set():
    x, y = pair(1)
    a, b = pair(2)
    c, d = pair(3)
    send, one, other, two = messages(_page(x, y, a, b), _page(x, y, c, d))
    send["tool_calls"] += other["tool_calls"]
    result = quote_targets.fresh([send, two, one])
    assert result == quote_targets.fresh([send, one, two])
    assert [(r.decision, r.issued, len(r.targets)) for r in result] == [(2, 1, 2), (2, 2, 1)]
    assert [t.request for r in result for t in r.targets] == ["private-1", "private-2", "private-3"]
    assert not quote_targets.fresh([send, two, one, two])


def test_prior_contradiction_vetoes_a_new_request_without_erasing_others():
    x, y = pair(1)
    a, b = pair(2)
    (group,) = plan(_page({**y, CODE: 200}), _page(x, y, a, b))
    assert group.targets == (quote_inquiry.Target("private-2", 3, 4),)
    assert not plan(_page(x, {**y, REQ: "different"}))


def test_delayed_reply_follows_visibility_not_issue_time():
    send, one, other, two = messages(_page(*pair(1)), _page(*pair(2)))
    (group,) = quote_targets.fresh([send, other, two, {"role": "assistant", "content": "waiting"}, one])
    assert (group.decision, group.issued) == (4, 1)
    assert group.targets == (quote_inquiry.Target("private-1", 1, 2),)


def test_replay_preserves_the_prefix_and_counts_a_later_veto_and_archive_position():
    a, b = pair(1)
    raw = _raw(_page(a, b, *pair(2)), _page({**b, CODE: 200}))
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    report = replay.review(raw)
    assert raw == before
    assert report["pages"] == [
        {"decision": 2, "issued": 1, "call": 2, "targets": 2, "retained": 1, "corroborated": 2}
    ]
    assert "private" not in repr(report)


def test_a_changed_archive_cannot_supply_or_erase_a_visible_target():
    raw = _raw(_page(*pair(1)))
    raw["tool_calls"][0]["result"]["data"] = "tampered"
    (page,) = replay.review(raw)["pages"]
    assert (page["targets"], page["retained"], page["corroborated"]) == (1, 1, 0)
