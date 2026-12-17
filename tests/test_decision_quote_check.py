"""The observer may surface a current caller/selector discrepancy without naming a receiver."""

import json
from copy import deepcopy

import pytest
from test_cart_quote_coach import history
from test_decision_stream import _run
from test_endpoint_overlap_review import _exchange
from test_quote_selector_scope import _source
from test_service_projection_guards import base

from triage import decision_review, quote_coach


def _review(prefix, final=True):
    pending = {"role": "assistant", "content": "private answer"}
    if not final:
        pending = _source("all", False, cid="unsent")[0]
    messages = [*prefix, pending]
    original = deepcopy(messages)
    direct = decision_review.review(messages)
    assert direct["state"] == ("answer" if final else "tools")
    wire = json.dumps(messages).encode() + b"\n"
    (note,) = _run(wire, limit=len(wire))
    assert messages == original and direct == note
    assert not any(
        s in repr(note)
        for s in ("private", "192.0.2.", "tool_call_id", "jq_expr", "frontend-", "fixture-member")
    )
    return note.get("quote_check")


@pytest.mark.parametrize("final", [True, False])
@pytest.mark.parametrize("order", ["same_decision", "later", "prior"])
def test_emission_is_tied_to_actual_receipts_not_the_proposed_action(final, order):
    msgs = history(order)
    first = _review(msgs[:2], final)
    assert first["action"] == "configuration" and first["selector_state"] == "unknown"
    assert first["same_reference_ports"] is None and not first["related_shared_reads"]
    after = _review(msgs, final)
    assert after["action"] == "receiver" and after["selector_state"] == "different"
    assert after["same_reference_ports"] is True and "只查端口" in after["advice"]
    assert after["related_shared_reads"] == [after["shared"][0]["issued"]]
    assert after["decision"] == (3 if order == "same_decision" else 4)
    assert after["selector"][0]["ports"] == "not_projected"
    assert after["method_entry"] == after["receiver"] == "unknown"
    assert _review(msgs[:2], final) == first


@pytest.mark.parametrize(
    "app,expected,compare",
    [
        ("shippingservice", "expected", None),
        ("cartservice", "different", False),
        ("paymentservice", "different", True),
        ("frontend", "different", None),
    ],
)
@pytest.mark.parametrize("final", [True, False])
def test_scope_of_reference_port_comparison(app, expected, compare, final):
    msgs = history()
    params, data = base()
    data["results"][0]["selector"]["app"] = app
    a, b, _ = _exchange(params, data, "service-query")
    msgs[2]["tool_calls"][0] = a["tool_calls"][0]
    msgs[4] = b
    note = _review(msgs, final)
    assert note["selector_state"] == expected and note["same_reference_ports"] is compare
    assert bool(note["related_shared_reads"]) == (app == "paymentservice")
    assert ("只查端口" in note["advice"]) == (compare is True)


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("final", [True, False])
def test_two_selector_values_require_version_check_even_after_shared_endpoints(wrapped, final):
    msgs = [*history(), *_source("all", wrapped, correct=True)]
    note = _review(msgs, final)
    assert note["selector_state"] == "conflict" and note["action"] == "versions"
    assert note["same_reference_ports"] is None and not note["related_shared_reads"]
    assert "只查端口" not in note["advice"] and "版本" in note["advice"]


@pytest.mark.parametrize(
    "damage", ["wrong_action", "wrong_code", "invalid", "outside", "new_turn", "no_caller"]
)
def test_no_old_or_unsupported_route_carried_forward(damage):
    msgs = history()
    if damage == "wrong_action":
        msgs[1]["content"] = msgs[1]["content"].replace("GetQuote", "GetOther").replace("quote", "other")
    if damage == "wrong_code":
        msgs[1]["content"] = msgs[1]["content"].replace("Unimplemented", "Unavailable")
    if damage == "invalid":
        msgs[1]["content"] = "private"
    if damage == "outside":
        msgs.extend(_source("excluded", False))
    if damage == "new_turn":
        msgs.extend(_exchange(*base(), "last")[:2])
        msgs[-1]["content"] = "unrelated"
    if damage == "no_caller":
        msgs = msgs[2:]
    assert _review(msgs) is None and quote_coach.decision(msgs) is None
