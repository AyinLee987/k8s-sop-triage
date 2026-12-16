"""Synthetic, reversible model-side query hints. No dispatcher or model dependencies."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_coach_adapter import ToolCallResult, _dispatch
from test_coach_feedback import _tag
from test_coach_trial import Fake, _sample
from test_endpoint_feedback import Result
from test_query_arguments import _FILTER, _LABEL, broken
from test_query_arguments_conflict import _legacy
from test_query_arguments_history import _history, _messages
from test_query_comparison import KIND, MISSING

from triage import coach_feedback as feedback
from triage import query_arguments, tool_evidence

V2 = "tool-errors-v2"


def _unquoted(kind="jq", field=None):
    raw = _history([kind])
    request, reply = _messages(raw, 0)
    request["function"]["arguments"] = broken(kind, field)
    return request, Fake(reply, raw["tool_calls"][0])


@pytest.mark.parametrize(
    "kind,field", [("table", "filter_pattern"), ("table", "label_selector"), ("jq", "label_selector")]
)
def test_query_hint_is_opt_in_fixed_and_round_trips_without_claiming_a_successful_query(kind, field):
    assert feedback.MODE == "tool-errors-v1" and feedback.ARGUMENT_MODE == V2
    request, call = _unquoted(kind, field)
    reply = call.reply
    original = deepcopy((request, vars(call)))
    assert query_arguments.visible(request, reply)
    assert query_arguments.empty_receipt(request, reply, call.client)
    assert feedback.bound(request, reply, call.client) is False
    assert feedback.hint(request, reply) is feedback.trial(request, call) is None
    assert feedback.visible(request, reply) == (reply, False)

    note = feedback.hint(request, reply, mode=V2)
    assert note.isascii() and field in note and "Double-quote" in note
    assert "check" in note.lower() and "identical request" in note.lower()
    for token in (
        _FILTER,
        _LABEL,
        "my-demo",
        "CrashLoopBackOff",
        request["id"],
        ".metadata.name",
        "boutique",
        KIND,
        MISSING,
    ):
        assert token not in note
    alternate = deepcopy(request)
    value = "private-filter" if field == "filter_pattern" else "app=private-app"
    alternate["function"]["arguments"] = broken(kind, field, value)
    assert feedback.hint(alternate, reply, mode=V2) == note

    tagged = feedback.trial(request, call, mode=V2)
    assert tagged == _tag(reply, note)
    assert feedback.visible(request, tagged, mode=V2) == (reply, True)
    assert feedback.hint(request, tagged, mode=V2) is None
    with pytest.raises(ValueError):
        feedback.visible(request, tagged)
    with pytest.raises(ValueError):
        feedback.visible(request, reply, mode=V2)
    assert (request, vars(call)) == original


@pytest.mark.parametrize("kind", ["log", "query", "table"])
def test_original_coach_hints_are_identical_in_both_modes(kind):
    request, call = _sample(kind)
    note = feedback.hint(request, call.reply)
    assert note and feedback.hint(request, call.reply, mode=V2) == note
    tagged = feedback.trial(request, call)
    assert tagged == feedback.trial(request, call, mode=V2) == _tag(call.reply, note)
    assert feedback.visible(request, tagged, mode=V2) == (call.reply, True)
    with pytest.raises(ValueError):
        feedback.visible(request, call.reply, mode=V2)


@pytest.mark.parametrize("change", ["field", "extra", "id", "diagnostic", "text"])
def test_v2_rejects_substituted_or_competing_metadata_and_changed_evidence(change):
    request, call = _unquoted("table")
    note = feedback.hint(request, call.reply, mode=V2)
    tagged = _tag(call.reply, note)
    if change == "field":
        request["function"]["arguments"] = broken("table", "label_selector")
    elif change == "extra":
        tagged = _tag(call.reply, note, endpoint_query_hint="private-extra")
    elif change == "id":
        tagged = _tag(call.reply, note, tool_call_id="private-other")
    elif change == "diagnostic":
        tagged["content"] = tagged["content"].replace("resource type", "private-resource", 1)
    else:
        tagged = _tag(call.reply, note + " private-change")
    with pytest.raises(ValueError):
        feedback.visible(request, tagged, mode=V2)


@pytest.mark.parametrize(
    "kind,diagnostic", [("table", MISSING.replace('""', '"nodes"')), ("jq", KIND + " nodes")]
)
def test_an_unresolved_named_resource_cannot_authorize_a_quote_hint(kind, diagnostic):
    _, request, reply, client = _legacy(kind, diagnostic)
    assert query_arguments.empty_receipt(request, reply, client)
    assert query_arguments.visible(request, reply) is None
    assert feedback.hint(request, reply, mode=V2) is None
    assert feedback.visible(request, reply, mode=V2) == (reply, False)
    assert feedback.trial(request, Fake(reply, client), mode=V2) is None


@pytest.mark.parametrize(
    "where,patch",
    [
        ("client", {"params": {}}),
        ("client", {"tool_call_id": "private-id"}),
        ("client", {"endpoint_query_hint": "private-note"}),
        ("result", {"name": "other"}),
        ("result", {"role": "assistant"}),
        ("result", {"result": {}}),
        ("result", {"params": {"kind": "pods"}}),
        ("result", {"params": None}),
        ("result", {"status": "error"}),
        ("result", {"images": ["private-image"]}),
        ("result", {"data": "private-body"}),
    ],
)
def test_visible_candidate_still_requires_a_single_matching_empty_receipt(where, patch):
    request, call = _unquoted()
    layer = call.client if where == "client" else call.client["result"]
    layer.update(patch)
    original = deepcopy((request, vars(call)))
    assert feedback.hint(request, call.reply, mode=V2)
    assert feedback.trial(request, call, mode=V2) is None
    assert original == (request, vars(call))


@pytest.mark.parametrize("behavior", ["client", "next_message", "altered_body", "additional_field"])
def test_v2_serializer_side_effects_veto_the_note_without_mutating_the_original(behavior):
    request, call = _unquoted()
    call.behavior = behavior
    original = deepcopy((request, vars(call)))
    assert feedback.trial(request, call, mode=V2) is None
    assert original == (request, vars(call))


class EmptyParamsResult(ToolCallResult):
    """A tool with an empty argument object omits the echo in the model message."""

    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        reply = super().to_llm_message(extra_metadata, supports_vision)
        if not self.result.params:
            _, header, body = reply["content"].partition(tool_evidence._META)
            reply["content"] = header + body
        return reply


def _worker(kind):
    request, fake = _unquoted(kind)
    worker = SimpleNamespace(id=request["id"], function=SimpleNamespace(**request["function"]))
    call = EmptyParamsResult(worker.id, worker.function.name, Result(**deepcopy(fake.client["result"])))
    return request, worker, call


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_adapter_reaches_v2_only_by_explicit_selection_and_keeps_the_plain_client(kind):
    request, worker, call = _worker(kind)
    original, client = call.to_llm_message(), deepcopy(call.to_client_dict())
    assert feedback.adapt(_dispatch, EmptyParamsResult)(call, worker).to_llm_message() == original
    dispatch = feedback.adapt(_dispatch, EmptyParamsResult, mode=V2)
    assert dispatch._coach_feedback_mode == V2
    result = dispatch(call, worker)
    tagged = result.to_llm_message()
    assert feedback.visible(request, tagged, mode=V2) == (original, True)
    assert result.to_llm_message(supports_vision=False) == tagged
    assert result.to_llm_message({"other": 1}) == call.to_llm_message({"other": 1})
    assert original == call.to_llm_message()
    assert client == call.to_client_dict() == result.to_client_dict()


@pytest.mark.parametrize(
    "location,key,value",
    [
        ("worker", "tool_call_id", "private-other"),
        ("worker", "tool_name", "other"),
        ("worker", "params", {}),
        ("function", "tool_call_id", "private-other"),
        ("function", "tool_name", "other"),
        ("function", "result", {"status": "success"}),
    ],
)
def test_v2_worker_snapshot_must_not_hide_conflicting_attributes(location, key, value):
    _, worker, call = _worker("jq")
    setattr(worker if location == "worker" else worker.function, key, value)
    returned = feedback.adapt(_dispatch, EmptyParamsResult, mode=V2)(call, worker)
    assert returned.to_llm_message() == call.to_llm_message()
    assert returned.to_client_dict() == call.to_client_dict()


def test_conflict_introduced_during_dispatch_preserves_the_one_completed_result():
    _, worker, call = _worker("table")
    seen = []

    def invoke(dispatcher, tool_to_call):
        seen.append(tool_to_call)
        tool_to_call.function.tool_call_id = "private-other"
        return call

    result = feedback.adapt(invoke, EmptyParamsResult, mode=V2)(None, worker)
    assert seen == [worker]
    assert result.to_llm_message() == call.to_llm_message()


def test_unknown_mode_cannot_silently_select_either_annotation_policy():
    request, call = _unquoted()
    mode = "tool-errors-v3"
    with pytest.raises(ValueError):
        feedback.hint(request, call.reply, mode=mode)
    with pytest.raises(ValueError):
        feedback.visible(request, call.reply, mode=mode)
    with pytest.raises(ValueError):
        feedback.trial(request, call, mode=mode)
    with pytest.raises(ValueError):
        feedback.adapt(_dispatch, EmptyParamsResult, mode=mode)
