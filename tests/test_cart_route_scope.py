"""Audit a frozen cart route against earlier and later synthetic tool batches."""

from copy import deepcopy

import pytest
from test_cart_gap_coach import filtered
from test_cart_reply_guards import _page
from test_cart_reply_guards import _raw as _fixture
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_cart_rpc_review import example
from test_cart_service_assist import _parallel
from test_visible_failures import CODE

from scripts import cart_route_scope as scope


def _raw(*pages):
    raw = _fixture(*pages)
    # The generic fixture includes a leading newline only in the visible body.
    for call in raw["tool_calls"]:
        call["result"]["data"] = "\n" + call["result"]["data"]
    return raw


def _audit(raw):
    before = deepcopy(raw)
    counts = scope.audit(raw)
    assert before == raw
    assert all("private" not in k and type(v) is int for k, v in counts.items())
    return counts


def _pair(i, reason=QUOTE):
    return example(reason, f"private-{i}")


def test_new_old_and_unresolved_across_reversed_parallel_pages():
    a, b, c = _pair(0), _pair(1, CONVERT), _pair(2)
    d, e = _pair(3)[1], _pair(4)[1]
    raw = _raw(_page(*a, *b), _page(*a, *c, d, d), filtered(e))
    h = raw["messages"]
    h[2:6] = [{"role": "assistant", "tool_calls": h[2]["tool_calls"] + h[4]["tool_calls"]}, h[5], h[3]]
    raw["tool_calls"].reverse()
    result = _audit(raw)
    assert result["selected"] == result["source_pages"] == 1
    assert result["source_new"] == result["source_earlier"] == result["source_missing"] == 1
    assert result["batch_new"] == result["batch_earlier"] == 1
    assert result["batch_missing"] == result["prefix_earlier"] == result["prefix_missing"] == 2
    assert result["gap_targets_same"] == result["first_seen_same"] == 1


@pytest.mark.parametrize("prior", [False, True])
def test_masked_mix_and_a_narrower_followup_have_different_denominators(prior):
    pairs = [_pair(i, QUOTE if i < 6 else CART) for i in range(9)]
    done = [d for _, d in pairs]
    known = [r for pair in pairs[:6] for r in pair]
    pages = (_page(*done), _page(*known)) if prior else (_page(*known, *done[6:], *done[6:]),)
    result = _audit(_raw(*pages))
    assert result["source_new"] == result["prefix_new"] == 6
    assert result["prefix_missing"] == 3
    assert result["source_missing"] == result["batch_missing"] == (0 if prior else 3)
    assert not result["with_gaps"]  # no narrow filter, no advice


def test_first_visible_gap_can_precede_selection_and_advice_can_follow_it():
    d = _pair(1)[1]
    result = _audit(_raw(_page(d), _page(*_pair(2)), filtered(d), filtered(d)))
    assert result["prefix_missing"] == result["first_seen_before"] == result["seen_before_advice"] == 1
    assert result["gap_decisions_after"] == 2
    assert result["gap_targets"] == result["gap_targets_after"] == 1
    assert not result["selected_targets_in_gaps"]


def test_earlier_gap_resolved_at_selection_not_reopened_by_later_conflict():
    e, d = _pair(1)
    raw = _raw(filtered(d), _page(e, d), _page({**d, CODE: 200}))
    result = _audit(raw)
    assert (
        result["selected_targets_in_gaps"] == result["first_seen_before"] == result["gap_targets_before"] == 1
    )
    assert result["prefix_missing"] == 0 and result["source_new"] == 1


def test_conflicting_requests_and_http_successes_do_not_count():
    a, b, c = _pair(1), _pair(2)[1], _pair(3)[1]
    result = _audit(_raw(_page(*a, b, {**b, CODE: 200}, {**c, CODE: 200})))
    assert result["source_new"] == 1 and result["prefix_missing"] == 0


def test_no_service_and_bad_receipt_for_first_unfiltered_completion():
    d = _pair(0)[1]
    raw = _raw(_page(d), filtered(d))
    result = _audit(raw)
    assert result["first_seen_no_selection"] == result["gap_targets_no_selection"] == 1
    raw["tool_calls"][0]["result"]["data"] = "mismatched"
    with pytest.raises(ValueError):
        scope.audit(raw)


def test_reordered_parallel_witness_is_counted_once():
    p = _page(*_pair(0))
    raw = _raw(p, p)
    raw["messages"][:-1] = _parallel(p, p)
    result = _audit(raw)
    assert result["selected"] == result["source_pages"] == result["batch_new"] == 1
