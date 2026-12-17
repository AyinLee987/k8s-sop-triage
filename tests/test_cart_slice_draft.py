"""A caller-backed pending edit never uses archived queries or a future response."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CONVERT, QUOTE
from test_cart_rpc_review import example
from test_dispatch_response import _Model
from test_service_decision import _pair
from test_visible_failures import CODE

from scripts import service_pair_controls as controls
from triage import cart_slice_draft as draft
from triage import dispatch_response

_ROOT = '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],'
_MEMBERS = "members:[.endpoints[]? | {addresses,ready:.conditions.ready"
_END = "}]}"


def _logs():
    return messages(_page(*example(QUOTE, "private")))


def _request(expr=None, *, cid="slice", **edits):
    args = {
        **controls._fixed("shippingservice", "endpointslices"),
        "label_selector": None,
        "jq_expr": expr or _ROOT + _MEMBERS + _END,
        **edits,
    }
    return {
        "type": "function",
        "id": cid,
        "function": {"name": "kubernetes_jq_query", "arguments": json.dumps(args, indent=2)},
    }


def _assistant(*requests):
    return {"role": "assistant", "content": "private note", "tool_calls": list(requests)}


def _model(msg):
    calls = [_Model(**{**q, "function": _Model(**q["function"])}) for q in msg["tool_calls"]]
    return _Model(**{**msg, "tool_calls": calls, "other": {"key": False}, "optional": None})


@pytest.mark.parametrize("nested", ("", ",ports", ",variant:.ports", ",pp:[.ports[]? | {name,port}]"))
@pytest.mark.parametrize("wrapped", (False, True))
@pytest.mark.parametrize("index", (0, 1))
@pytest.mark.parametrize("name", ("", "name:.metadata.name,"))
def test_add_only_a_guarded_sibling_preserving_all_visible_and_hidden_fields(nested, wrapped, index, name):
    expr = _ROOT + name + _MEMBERS + nested + _END
    if wrapped:
        expr = " [ " + expr + "  ]\n"
    service = _pair("service", service="shippingservice")[0]["tool_calls"][0]
    calls = [service]
    calls.insert(index, _request(expr))
    pending = _assistant(*calls)
    source = _logs() + [pending]
    model = _model(pending)
    before = deepcopy(source), model.model_dump()
    result = draft.prepare(source)
    assert result.state == "ready" and result.positions == (index + 1,)
    changed = deepcopy(result.message)
    fn = changed["tool_calls"][index]["function"]
    addition = "," + draft._ALIAS + ":" + draft._FIELDS
    assert fn["arguments"].count(addition) == 1
    fn["arguments"] = fn["arguments"].replace(addition, "")
    assert changed == pending
    view = dispatch_response.prepare_cart(source[:-1], model)
    assert view.state == "ready" and view.positions == result.positions
    assert view.message.model_dump(**dispatch_response._WIRE) == {**result.message, "other": {"key": False}}
    assert view.message.other is not model.other
    assert draft.prepare(source[:-1] + [result.message]).state == "unchanged"
    assert (source, model.model_dump()) == before
    for token in ("private", "kubernetes", "jq_expr", "ports[]", "shippingservice"):
        assert token not in repr(result) + repr(view)


@pytest.mark.parametrize(
    "case",
    (
        "wrong_service",
        "two",
        "identity",
        "missing",
        "split",
        "repeat",
        "slice_read",
        "parallel",
        "unclear",
        "untrusted",
        "pending",
        "not_pending",
        "marker",
        "no_log",
        "stale",
    ),
)
def test_one_unsent_first_projection_and_one_uncontested_target_required(case):
    e, d = example(QUOTE, "private")
    history = _logs()
    pending = _assistant(_request())
    if case == "wrong_service":
        history = messages(_page({**e, "error": "shippingservice"}, d))
    if case == "two":
        history = messages(_page(e, d, *example(CONVERT, "second")))
    if case == "identity":
        history = messages(_page(e, d), _page({**d, CODE: 200}))
    if case == "missing":
        history = messages(_page(d))
    if case == "split":
        history = messages(_page(e), _page(d))
    if case == "repeat":
        history += list(_pair("slice", service="shippingservice"))
    if case == "slice_read":
        history += list(_pair("slice", service="cartservice"))
    if case == "parallel":
        pending["tool_calls"].append(_request(cid="other"))
    if case == "unclear":
        req = _request(cid="ambiguous")
        req["function"]["arguments"] = "not json"
        pending["tool_calls"].append(req)
    if case == "untrusted":
        history[-1]["content"] = "tool_call_metadata={}"
    if case == "pending":
        history.pop()
    if case == "not_pending":
        pending = {"role": "user", "content": "request"}
    if case == "marker":
        pending["pending_approval"] = False
    if case == "no_log":
        history = []
    if case == "stale":
        history[-1]["status"] = "pending_approval"
    result = draft.prepare(history + [pending])
    assert result.state in ("invalid", "held", "unchanged") and not result.positions and result.message is None


@pytest.mark.parametrize(
    "expr",
    [
        _ROOT + _MEMBERS + ",pp:[.ports[]|.port]" + _END,
        _ROOT + "ports:.ports," + _MEMBERS + _END,
        _ROOT + "ports:[.ports[]?|.port]," + _MEMBERS + _END,
        _ROOT + "slicePorts:.metadata.name," + _MEMBERS + _END,
        _ROOT + "SlicePorts:.metadata.name," + _MEMBERS + _END,
        _ROOT + _MEMBERS + ",slicePorts:.zone" + _END,
        _ROOT + _MEMBERS.replace(".conditions.ready", ".hostname") + _END,
        _ROOT + _MEMBERS.replace("addresses", "addr:[.addresses[]|.ip]") + _END,
        _ROOT + _MEMBERS.replace("addresses", "hostname") + _END,
        _ROOT.replace("service-name", "other") + _MEMBERS + _END,
        _ROOT.replace("svc:", "ready:") + _MEMBERS + _END,
        _ROOT.replace(" | {", ' | select(.metadata.name=="sample") | {') + _MEMBERS + _END,
        _ROOT + _MEMBERS + _END + "|.svc",
        _ROOT + _MEMBERS + _END + " " * 4000,
    ],
)
def test_no_edit_when_scope_projection_or_alias_is_ineligible(expr):
    assert draft.prepare(_logs() + [_assistant(_request(expr))]).message is None


@pytest.mark.parametrize(
    "key,value",
    (
        ("namespace", "other"),
        ("namespace", None),
        ("field_selector", "metadata.name=example"),
        ("label_selector", "other=value"),
        ("kind", "services"),
        ("kind", "EndpointSlices"),
        ("extra", "ignored"),
    ),
)
def test_never_widen_scope_or_repair_another_tool(key, value):
    assert draft.prepare(_logs() + [_assistant(_request(**{key: value}))]).message is None


def test_logged_quote_still_valid_after_a_separate_service_read():
    history = _logs() + list(_pair("service", service="shippingservice"))
    assert draft.prepare(history + [_assistant(_request())]).state == "ready"
    model = _model(_assistant(_request()))
    model.tool_calls[0].function.pending_approval = False
    assert dispatch_response.prepare_cart(history, model).state == "invalid"
