"""One output for the pending turn. Synthetic messages only."""

import json
from copy import deepcopy

import pytest
from test_cart_burst import _group
from test_cart_claim import _msg
from test_cart_gap_coach import filtered, prefix
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_slice_draft import _logs
from test_deployment_fallback import _input
from test_dispatch_budget import _quote
from test_dispatch_draft_mixed import _mixed
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_table_dispatch import _prefix

from scripts.cart_slice_dispatch import _batch
from triage import decision_review as observer


def _check(history):
    before = deepcopy(history)
    result = observer.review(history)
    assert before == history and result == observer.review(tuple(history))
    encoded = json.dumps(result, allow_nan=False)
    assert all(
        t not in encoded
        for t in ("private", "frontend-", "metadata.name", "jq_expr", "tool_call_id", 'arguments":')
    )
    return result


def test_link_failed_call_to_new_query_without_echoing_either():
    view = _check(_prefix([_bad()], [query(SECOND)]))
    assert (view["state"], view["turn"], view["requests"]) == ("tools", 2, 1)
    assert view["reply_issues"] == [{"tool": "jq", "diagnostic": "jq_index", "issued": 1}]
    (warning,) = view["notices"]
    assert warning["issued"] == 2 and warning["position"] == 1 and warning["prior"] == [1]
    assert view["candidate"] == {
        "state": "candidate",
        "kind": "address_field",
        "position": 1,
        "sibling_notices": 0,
    }


def test_potential_first_change_need_not_be_an_error():
    history = [*_logs(), _batch("shippingservice", False, False)]
    view = _check(history)
    assert view["candidate"]["kind"] == "caller_ports"
    assert not view["notices"] and not view["reply_issues"]


def test_never_auto_choose_multiple_candidates():
    history, _ = _mixed()
    note = _check(history)
    assert note["candidate"]["state"] == "multiple" and len(note["notices"]) >= 2


@pytest.mark.parametrize("cache", [None, 0, 100])
def test_log_syntax_preview_only(cache):
    msgs = _quote()
    if cache is not None:
        msgs[-1]["token_count"] = cache
    result = _check(msgs)
    assert result["candidate"]["kind"] == "quote_log" and not result["reply_issues"]


def test_runtime_dependent_syntax_never_changes_on_its_own():
    note = _check([_input()])
    (finding,) = note["notices"]
    assert finding["reason"] == "jq_fallback" and note["candidate"]["state"] == "none"


def test_report_and_latest_cart_gap_can_be_reviewed_together():
    rows = _group(10, 11, 12)[1::2]
    view = _check([*prefix(filtered(*rows)), _msg()])
    assert view["state"] == "answer" and view["cart_gap"]["count"] == 3
    assert view["cart_claim"]["state"] == "count_only" and not view["requests"]
    assert view["candidate"] is None and not view["notices"]


def test_reading_another_history_cannot_change_the_original():
    quiet = [{"role": "assistant", "content": "private answer"}]
    first = _check(quiet)
    other = _check([*messages(_page(*_group(11, 12, 13))), _msg()])
    assert first["state"] == "answer" and first["cart_claim"] is None
    assert other["cart_claim"]["state"] == "count_only" and _check(quiet) == first


@pytest.mark.parametrize(
    "messages_in",
    [
        None,
        1,
        "",
        {},
        [],
        [None],
        [{"role": "assistant"}],
        [{"role": "tool"}],
        [{"role": "assistant", "content": " "}],
        [{"role": "assistant", "content": "ok", "pending_approval": False}],
    ],
)
def test_invalid_input_returns_closed_signal_only(messages_in):
    assert observer.review(messages_in) == {"version": 1, "state": "invalid"}


@pytest.mark.parametrize(
    "case",
    [
        "provider",
        "signature",
        "function",
        "call",
        "index",
        "invalid_count",
        "bad_id",
        "missing",
        "pending",
        "extra",
        "cached",
        "mixed",
    ],
)
def test_reject_ambiguous_pending_or_incomplete_prior_batch(case):
    msgs = _prefix([_bad()], [query(SECOND)])
    pending = msgs[-1]
    call = pending["tool_calls"][0]
    if case == "provider":
        pending["provider_specific_fields"] = {"refusal": "private"}
    elif case == "signature":
        pending["signature"] = "private"
    elif case == "call":
        call["thought_signature"] = "private"
    elif case == "function":
        call["function"]["signature"] = "private"
    elif case == "index":
        call["index"] = False
    elif case == "invalid_count":
        pending["token_count"] = -1
    elif case == "bad_id":
        call["id"] = msgs[-2]["tool_call_id"]
    elif case == "missing":
        msgs.pop(-2)
    elif case == "pending":
        msgs[-2]["pending_approval"] = False
    elif case == "extra":
        msgs.insert(-1, deepcopy(msgs[-2]))
    elif case == "cached":
        pending["token_count"] = True
    else:
        pending["tool_calls"].append({**call, "index": 1, "id": "private-extra"})
    assert _check(msgs) == {"version": 1, "state": "invalid"}
