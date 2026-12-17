"""No dispatch. Group only the original page, check cumulative numbering and partial results."""

import json
import re
from copy import deepcopy

import pytest
from test_cart_focus_group import _REASON
from test_cart_gap_coach import filtered, prefix, together
from test_cart_rpc_review import example

from triage import cart_batches as batch
from triage import cart_focus


def setup_pages(count=3):
    pairs = [example(_REASON, f"private-{i}") for i in range(count)]
    initial = filtered(*(p[1] for p in pairs))
    msgs = prefix(initial)
    drafts = batch.preview(msgs, 1, budget=count)
    later = []
    for item in drafts.batches:
        rows = [r for line in item.completion_lines for r in pairs[line - 1]]
        rows.extend([rows[-1]] * (count - len(rows)))
        later.append(filtered(*rows, include=item.params["filter"]))
    return msgs, prefix(initial, *later)[2:], drafts


@pytest.mark.parametrize("cap", [1, 2, 3, 4, 5, 6, 7, 8, 9, 12])
def test_same_row_limit_and_consistent_budget_prefix(cap):
    msgs, extra, plan = setup_pages(cap)
    assert "private" not in repr(plan)
    per = cap // 3
    if per == 0:
        assert plan.batches == () and plan.deferred == tuple(range(1, cap + 1))
        return
    assert not plan.deferred
    assert all(item.params["limit"] == cap and 1 <= len(item.completion_lines) <= per for item in plan.batches)
    for budget in range(len(plan.batches) + 1):
        shorter = batch.preview(msgs, 1, budget=budget)
        assert shorter.batches == plan.batches[:budget]
        n = min(cap, per * budget)
        assert shorter.deferred == tuple(range(n + 1, cap + 1))
        result = batch.link(msgs, 1, extra[: 2 * budget], budget=budget)
        assert result["pending"] == list(shorter.deferred) and not result["unresolved"]
        assert [r["line"] for r in result["recovered"]] == list(range(1, n + 1))
        for r in result["recovered"]:
            ref = r["later"]
            assert ref["issued"] == ref["turn"] == 2 + (r["line"] - 1) // per
            assert ref["visible_from"] == ref["turn"] + 1
        assert "private" not in json.dumps(result)


@pytest.mark.parametrize("budget", [-1, 1.0, True, None, "1"])
def test_invalid_budget_is_not_a_clean_abstention(budget):
    msgs, _, _ = setup_pages()
    assert batch.preview(msgs, 1, budget=budget) is None
    assert batch.link(msgs, 1, [], budget=budget) is None


@pytest.mark.parametrize("kind", ["raw", "escaped", "exact", "over"])
def test_allow_long_sets_but_never_publish_an_oversized_filter(kind):
    keys = {
        "raw": [str(i) + "x" * 120 for i in range(9)],
        "escaped": [str(i) + "-" * 100 for i in range(8)],
        "exact": [str(i) + "x" * 110 for i in range(7)] + ["7" + "x" * 109],
        "over": [str(i) + "x" * 110 for i in range(8)],
    }[kind]
    rows = [example(_REASON, key)[1] for key in keys]
    msgs = prefix(filtered(*(rows * 3)))
    plan = batch.preview(msgs, 1, budget=2)
    assert plan and not plan.deferred
    if kind == "exact":
        assert len(plan.batches) == 1 and len(plan.batches[0].params["filter"]) == 1024
    else:
        assert len(plan.batches) == 2
        assert not cart_focus.group_preview(msgs, 1, events_only=True)
    assert [k for item in plan.batches for k in item.completion_lines] == list(range(1, len(rows) + 1))
    assert all(len(item.params["filter"]) <= 1024 for item in plan.batches)


def test_missing_error_is_different_from_not_attempted():
    msgs, _, plan = setup_pages()
    pairs = [example(_REASON, f"private-{i}") for i in range(3)]
    first = filtered(*(p[1] for p in pairs))
    one = filtered(*([pairs[0][1]] * 3), include=plan.batches[0].params["filter"])
    two = filtered(*pairs[1], pairs[1][1], include=plan.batches[1].params["filter"])
    extra = prefix(first, one, two)[2:]
    before = deepcopy((msgs, extra))
    result = batch.link(msgs, 1, extra, budget=3)
    assert result["unresolved"] == [1] and result["pending"] == [3]
    assert [r["line"] for r in result["recovered"]] == [2]
    assert (msgs, extra) == before
    assert batch.link(msgs, 1, extra, budget=1) is None


@pytest.mark.parametrize(
    "kind", ["duplicate", "incomplete", "order", "wrong_body", "wrong_scope", "excess", "altered", "extra_call"]
)
def test_unverified_chain_never_gives_partial_credit(kind):
    msgs, extra, plan = setup_pages()
    if kind == "duplicate":
        cid = extra[1]["tool_call_id"]
        extra[2]["tool_calls"][0]["id"] = extra[3]["tool_call_id"] = cid
    elif kind == "incomplete":
        extra.pop()
    elif kind == "order":
        extra[:4] = extra[2:4] + extra[:2]
    elif kind == "wrong_body":
        extra[3]["content"] = extra[3]["content"].replace("private-1", "private-2")
    elif kind == "wrong_scope":
        extra[2]["tool_calls"][0]["function"]["arguments"] = "{}"
    elif kind == "excess":
        extra.extend(extra[:2])
    elif kind == "altered":
        plan.batches[1].params["filter"] = "unverified"
        extra[2]["tool_calls"][0]["function"]["arguments"] = json.dumps(plan.batches[1].params)
    else:
        extra[0]["tool_calls"].append(deepcopy(extra[2]["tool_calls"][0]))
    assert batch.link(msgs, 1, extra, budget=3) is None


def test_two_parallel_pages_never_share_a_group():
    rows = [example(_REASON, f"private-{i}")[1] for i in range(6)]
    msgs = together(filtered(*rows[:3]), filtered(*rows[3:]))
    for issuer in (1, 2):
        plan = batch.preview(msgs, issuer, budget=3)
        assert len(plan.batches) == 3
        for i, b in enumerate(plan.batches):
            assert b.issued == issuer
            assert re.search(b.params["filter"], json.dumps(rows[i + 3 * (issuer - 1)]))
            assert sum(bool(re.search(b.params["filter"], json.dumps(row))) for row in rows) == 1
    assert batch.preview(msgs, 3, budget=3) is None
