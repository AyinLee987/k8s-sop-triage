"""Isolate coach serialization checks from Holmes, recorded outcomes and all real tools."""

from copy import deepcopy

import pytest
from test_coach_feedback import _log, _query, _tag
from test_endpoint_query import BAD_IP, IP, query
from test_log_arguments import ERR, SECRET
from test_table_columns import _service

from triage import coach_feedback as feedback

_PRIVATE = "private-serializer-marker"


class Fake:
    """Return shared dictionaries so unnoticed mutation of the serialized snapshot fails the trial."""

    def __init__(self, reply, client, behavior=None):
        self.reply = reply
        self.client = client
        self.behavior = behavior

    def to_client_dict(self):
        return self.client

    def to_llm_message(self, extra_metadata=None):
        if extra_metadata is None:
            return self.reply
        assert set(extra_metadata) == {feedback.KEY}
        tagged = _tag(self.reply, extra_metadata[feedback.KEY])
        if self.behavior == "client":
            self.client["result"]["data"] = _PRIVATE
        elif self.behavior == "next_message":
            self.reply["content"] += _PRIVATE
        elif self.behavior == "additional_field":
            tagged["private"] = _PRIVATE
        elif self.behavior == "altered_body":
            tagged["content"] += _PRIVATE
        elif self.behavior == "ignored":
            return self.reply
        elif self.behavior == "exception":
            raise ValueError(_PRIVATE)
        return tagged


def _sample(kind="query", behavior=None):
    if kind == "log":
        request, reply = _log()
        result = {"status": "error", "error": ERR, "params": {}, "data": ""}
    else:
        item = query(IP, err=BAD_IP) if kind == "query" else _service(label="app=private-selector")
        request, reply = _query(item)
        result = deepcopy(item["result"])
    client = {"tool_name": request["function"]["name"], "tool_call_id": request["id"], "result": result}
    return request, Fake(reply, client, behavior)


def _refuse(request, call):
    original = deepcopy((request, vars(call)))
    assert feedback.bound(request, call.reply, call.client) is False
    assert feedback.trial(request, call) is None
    assert original == (request, vars(call))


@pytest.mark.parametrize("kind", ["log", "table", "query"])
def test_trial_is_deterministic_and_only_the_fixed_hint_enters_metadata(kind):
    request, call = _sample(kind)
    original = deepcopy((request, vars(call)))
    assert feedback.bound(request, call.reply, call.client) is True
    note = feedback.hint(request, call.reply)
    assert isinstance(note, str) and note.strip()
    for token in (
        SECRET,
        ERR,
        request["id"],
        _PRIVATE,
        "private-selector",
        "SYNTH_1",
        "PORT_27",
        "shippingservice-x",
        "2025-",
        "Cannot index",
        "invalid array index",
    ):
        assert token not in note
    tagged = feedback.trial(request, call)
    assert tagged == _tag(call.reply, note)
    assert feedback.visible(request, tagged) == (call.reply, True)
    tagged["content"] = _PRIVATE
    assert feedback.trial(request, call) == _tag(call.reply, note)
    assert original == (request, vars(call))


@pytest.mark.parametrize(
    "layer,field,value",
    [
        ("client", "tool_call_id", _PRIVATE),
        ("client", "tool_name", "fetch_pod_logs"),
        ("client", "name", "kubernetes_tabular_query"),
        ("reply", "tool_name", "kubernetes_tabular_query"),
        ("client", "images", [_PRIVATE]),
        ("client", "data", _PRIVATE),
        ("reply", "return_code", False),
        ("result", "error", _PRIVATE),
        ("result", "params", {}),
        ("result", "images", [_PRIVATE]),
    ],
)
def test_a_valid_visible_error_cannot_override_a_conflicting_outcome(layer, field, value):
    request, call = _sample()
    target = {"client": call.client, "reply": call.reply, "result": call.client["result"]}[layer]
    target[field] = value
    _refuse(request, call)


@pytest.mark.parametrize("field", ["data", "params"])
def test_the_archived_query_must_be_the_same_even_when_the_hint_would_match(field):
    request, call = _sample()
    saved = call.client["result"]
    if field == "data":
        saved["data"] += " "
    else:
        saved["params"]["jq_expr"] += " "
    assert feedback.hint(request, call.reply)
    _refuse(request, call)


@pytest.mark.parametrize("damage", ["missing", "nonempty", "null", "wrong_error", "body", "images"])
def test_log_parse_error_requires_an_explicit_empty_parameter_object_and_no_competing_body(damage):
    request, call = _sample("log")
    result = call.client["result"]
    if damage == "missing":
        del result["params"]
    elif damage == "nonempty":
        result["params"] = {"namespace": "boutique"}
    elif damage == "null":
        result["params"] = None
    elif damage == "wrong_error":
        result["error"] = _PRIVATE
    elif damage == "body":
        result["data"] = _PRIVATE
    else:
        call.reply["images"] = [_PRIVATE]
    _refuse(request, call)


@pytest.mark.parametrize(
    "behavior", ["client", "next_message", "additional_field", "altered_body", "ignored", "exception"]
)
def test_second_serialization_cannot_change_either_original_representation_or_emit_extra_content(behavior):
    request, call = _sample("log", behavior)
    before = deepcopy((request, vars(call)))
    assert feedback.bound(request, call.reply, call.client)
    assert feedback.trial(request, call) is None
    assert (request, vars(call)) == before
