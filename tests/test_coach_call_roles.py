"""No nested requests in a repair, an optional v2 hint or its replay."""

from copy import deepcopy

import pytest
from test_coach_query_serialization import (
    V2,
    EmptyParamsResult,
    _dispatch,
    _unquoted,
    _worker,
)
from test_dispatch_paused import _flag, _mixed
from test_dispatch_response import _models, _reject
from test_query_arguments_history import _history, _messages

from triage import coach_feedback as feedback
from triage import dispatch_draft, dispatch_review, query_arguments, tool_coach


def conflict(cid):
    return [{"id": cid, "function": {"name": "other"}}]


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize("where", ["request", "function", "reply", "client", "result"])
def test_ambiguous_nested_request_cannot_authorize_a_note_or_replay(kind, where):
    req, c = _unquoted(kind)
    tagged = feedback.trial(req, c, mode=V2)
    assert tagged
    item = {
        "request": req,
        "function": req["function"],
        "reply": c.reply,
        "client": c.client,
        "result": c.client["result"],
    }[where]
    item["tool_calls"] = conflict(req["id"])
    before = deepcopy((req, vars(c)))
    assert feedback.trial(req, c, mode=V2) is None
    assert not feedback.supports_hint(req, c.reply, c.client, mode=V2)
    assert not query_arguments.confirmed(req, c.reply, c.client)
    if where in ("request", "function", "reply"):
        assert feedback.hint(req, c.reply, mode=V2) is None
        if where == "reply":
            tagged["tool_calls"] = item["tool_calls"]
        with pytest.raises(ValueError):
            feedback.visible(req, tagged, mode=V2)
    else:
        assert feedback.hint(req, c.reply, mode=V2)
    assert before == (req, vars(c))


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize("key", ["tool_calls", "function", "arguments", "function_call", "custom"])
def test_same_result_for_argument_review_and_model_side_hint(kind, key):
    raw = _history([kind])
    request, reply = _messages(raw, 0)
    reply[key] = conflict(request["id"])
    assert not tool_coach.advise_query_arguments(raw["messages"][:-1])
    assert not query_arguments.inspect(raw)["rows"]
    assert not feedback.hint(request, reply, mode=V2)


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize("where", ["worker", "function"])
def test_worker_projection_must_not_silently_discard_a_second_call(kind, where):
    _, w, c = _worker(kind)
    (w if where == "worker" else w.function).tool_calls = conflict(w.id)
    result = feedback.adapt(_dispatch, EmptyParamsResult, mode=V2)(c, w)
    assert result.to_client_dict() == c.to_client_dict()
    assert result.to_llm_message() == c.to_llm_message()
    assert not feedback.marked(result.to_llm_message())


@pytest.mark.parametrize(
    "where", ["peer", "edited", "function", "peer_function", "old", "old_function", "reply"]
)
def test_pending_selection_cannot_copy_an_embedded_request(where):
    messages, _ = _mixed()
    _flag(messages, where, "tool_calls", conflict(messages[-1]["tool_calls"][1]["id"]))
    before = deepcopy(messages)
    assert dispatch_review.plan(messages).state == "invalid"
    assert dispatch_draft.prepare(messages).state == "invalid"
    assert messages == before


@pytest.mark.parametrize("where", ["worker", "function"])
def test_hidden_call_cannot_be_copied_even_when_both_dumps_omit_it(where):
    history, model = _models()
    item = model.tool_calls[1]
    obj = item if where == "worker" else item.function
    source = model.model_dump()
    obj.__class__ = type("Hidden", (type(obj),), {"tool_calls": conflict(item.id)})
    assert source == model.model_dump()
    _reject(history, model)
