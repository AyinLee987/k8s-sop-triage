"""Synthetic evidence never crosses calls, argument changes or text clipping."""

import gc
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from test_log_stages import ARGS

from triage import log_delivery as delivery


class Record(SimpleNamespace):
    pass


def pair():
    name = "fetch_pod_logs"
    cid = "synthetic"
    req = Record(id=cid, function=Record(name=name, arguments=json.dumps(ARGS)))
    body = "private row"
    result = Record(data=body, params=ARGS.copy(), error=None, return_code=0, status="success")
    call = Record(result=result, tool_call_id=cid, tool_name=name)
    meta = {"tool_name": name, "tool_call_id": cid}
    content = f"Params used for the tool call: {json.dumps(ARGS)}. The tool call output follows on the next line.\ntool_call_metadata={json.dumps(meta)}{body}"
    message = {"role": "tool", "name": name, "tool_call_id": cid, "content": content}
    return req, call, message


def observed(req, call, *, repeat=1, edit=None):
    def run(request):
        assert req is request
        for _ in range(repeat):
            assert backend(None, request) is call.result
        if edit:
            edit()
        return call

    with patch.object(
        delivery.log_observer, "profile", return_value=(call.result, {"check": "source"})
    ) as probe:
        backend = delivery.observe(lambda *_: call.result)
        returned, receipt = delivery.dispatch(run, req)
        assert returned is call and probe.call_count in (0, repeat)
    return receipt


def test_exact_message_and_object_are_both_required():
    req, call, msg = pair()
    receipt = observed(req, call)
    first = receipt.visible(req, call, msg)
    assert first == {"check": "source"}
    first.clear()
    assert receipt.visible(req, call, msg) == {"check": "source"}
    other_req, other_call, other_message = pair()
    assert not receipt.visible(other_req, other_call, other_message)
    assert not receipt.visible(other_req, call, msg)
    assert not receipt.visible(req, other_call, msg)
    assert not receipt.visible(req, Record(**vars(call)), msg)
    assert "private" not in repr(receipt)
    assert "private" not in str(vars(receipt))
    del call
    gc.collect()
    assert receipt._call() is None and receipt._result() is None


@pytest.mark.parametrize(
    "field,bad",
    [
        ("role", "system"),
        ("name", "other"),
        ("tool_call_id", "wrong"),
        ("status", "success"),
        ("function", None),
    ],
)
def test_conflicting_envelopes_discard_the_note(field, bad):
    req, call, msg = pair()
    receipt = observed(req, call)
    assert receipt.visible(req, call, {**msg, field: bad}) is None


@pytest.mark.parametrize(
    "change",
    ["body", "echo", "metadata", "trailing", "response", "arguments", "code", "request", "images", "coercion"],
)
def test_recheck_after_dispatch(change):
    req, call, msg = pair()
    receipt = observed(req, call)
    if change == "body":
        msg["content"] = msg["content"].replace("private", "deleted")
    elif change == "echo":
        msg["content"] = msg["content"].replace(ARGS["pod_name"], "other")
    elif change == "metadata":
        msg["content"] = msg["content"].replace("synthetic", "synthEtic")
    elif change == "trailing":
        msg["content"] += "\n"
    elif change == "response":
        call.result.data = "different"
        msg["content"] = msg["content"].replace("private row", call.result.data)
    elif change == "arguments":
        req.function.arguments += " "
    elif change == "code":
        call.result.return_code = False
    elif change == "request":
        req.tool_call_id = "another"
    elif change == "images":
        call.result.images = [{}]
    elif change == "coercion":
        call.result.params["limit"] = "10"
    assert not receipt.visible(req, call, msg)


def test_ambiguous_receipts_and_intervening_changes_do_not_bind():
    req, call, _ = pair()
    assert not observed(req, call, repeat=0)
    assert not observed(req, call, repeat=2)
    assert not observed(req, call, edit=lambda: setattr(call.result, "data", "clipped"))
    req, call, _ = pair()
    assert not observed(
        req, call, edit=lambda: setattr(req.function, "arguments", req.function.arguments + " ")
    )
    req, call, _ = pair()
    req.function.arguments = '{"limit":1,"limit":2}'
    assert not observed(req, call)
    req, call, _ = pair()
    req.function.tool_name = "other"
    assert not observed(req, call)


def test_exceptions_never_repeat_a_call_or_leak_context():
    req, call, _ = pair()
    invoke = Mock(side_effect=RuntimeError("stop"))
    with pytest.raises(RuntimeError, match="stop"):
        delivery.dispatch(invoke, req)
    invoke.assert_called_once_with(req)
    original = Mock(return_value=call.result)
    with patch.object(delivery.log_observer, "profile") as probe:
        assert delivery.observe(original)(None, req) is call.result
        probe.assert_not_called()
    original.assert_called_once_with(None, req)


def test_nested_dispatch_never_binds_an_inner_result_to_the_outer_request():
    req, call, msg = pair()

    def outer(request):
        inner = observed(request, call)
        assert inner.visible(req, call, msg)
        return call

    assert delivery.dispatch(outer, req) == (call, None)


@pytest.mark.parametrize(
    "level,extra",
    [
        ("request", {"arguments": "{}"}),
        ("request", {"id": "synthetic"}),
        ("function", {"tool_call_id": "spoof"}),
        ("function", {"tool_calls": []}),
        ("call", {"name": "other"}),
        ("result", {"name": "other"}),
        ("result", {"role": "assistant"}),
        ("call", {"params": {}}),
    ],
)
def test_hidden_identity_conflicts_never_survive(level, extra):
    req, call, msg = pair()
    receipt = observed(req, call)
    {"request": req, "function": req.function, "call": call, "result": call.result}[level].model_extra = extra
    assert not receipt.visible(req, call, msg)
    assert not observed(req, call)


@pytest.mark.parametrize("key,value", [("error", False), ("images", {}), ("images", []), ("status", "error")])
def test_falsey_result_mutations_are_checked(key, value):
    req, call, msg = pair()
    receipt = observed(req, call)
    setattr(call.result, key, value)
    assert not receipt.visible(req, call, msg)
