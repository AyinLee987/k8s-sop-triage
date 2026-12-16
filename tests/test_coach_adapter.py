"""Exercise coach dispatch and serialization on independent, synthetic result objects."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_feedback import Call, Result
from test_endpoint_query import BAD_IP, IP, query
from test_log_arguments import ERR, SECRET, broken
from test_table_columns import _service

from triage import cart_feedback, endpoint_feedback, log_feedback, tool_evidence
from triage import coach_feedback as feedback


class ToolCallResult(Call):
    """Reuse the Pydantic-style fields/constructor, with the pinned serializer's two envelope shapes."""

    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        meta = {**(extra_metadata or {}), "tool_name": self.tool_name, "tool_call_id": self.tool_call_id}
        header = tool_evidence._META + json.dumps(meta)
        message = {"role": "tool", "tool_call_id": self.tool_call_id}
        if self.result.status.value == "error":
            return {**message, "content": header + self.result.error + ":\n\n"}
        echo = tool_evidence._ECHO + json.dumps(self.result.params) + tool_evidence._END
        return {**message, "name": self.tool_name, "content": echo + header + self.result.data}


def _pair(kind="query"):
    if kind == "log":
        name, arguments = "fetch_pod_logs", broken()
        result = Result("error", {}, "")
        result.error = ERR
    else:
        item = query(IP, err=BAD_IP) if kind == "query" else _service(label="app=private-selector")
        name = item["tool_name"]
        result = Result(**deepcopy(item["result"]))
        arguments = json.dumps(result.params)
    fn = SimpleNamespace(name=name, arguments=arguments)
    req = SimpleNamespace(id="private-id", type="function", function=fn)
    return req, ToolCallResult(req.id, name, result)


def _dispatch(call, tool_to_call):
    return call


def _adapted(kind="query"):
    request, original = _pair(kind)
    tagged = feedback.adapt(_dispatch, ToolCallResult)(original, request)
    assert tagged is not original
    assert tool_evidence.metadata_field(tagged.to_llm_message()["content"], feedback.KEY)
    return original, tagged


@pytest.mark.parametrize("kind", ["log", "table", "query"])
def test_one_dispatch_and_repeatable_model_only_annotation(kind):
    req, call = _pair(kind)
    history = [{"synthetic": True}]
    request = {"id": req.id, "type": req.type, "function": vars(req.function)}
    original, client = call.to_llm_message(), deepcopy(call.to_client_dict())
    before = deepcopy((req, history))
    calls = []

    def invoke(dispatcher, tool_to_call, prior, **kwargs):
        calls.append((dispatcher, tool_to_call, prior, kwargs))
        return call

    run = feedback.adapt(invoke, ToolCallResult)
    assert run._coach_feedback_mode == feedback.MODE
    result = run("dispatcher", req, history, tool_number=2)
    note = feedback.hint(request, original)
    assert note and not any(text in note for text in (SECRET, req.id, "private-selector", "SYNTH_1"))
    for vision in (True, False, True):
        tagged = result.to_llm_message(supports_vision=vision)
        assert tagged == call.to_llm_message({feedback.KEY: note}, supports_vision=vision)
        assert feedback.visible(request, tagged) == (original, True)
        assert result.to_client_dict() == call.to_client_dict() == client
        assert call.to_llm_message() == original
    assert calls == [("dispatcher", req, history, {"tool_number": 2})]
    assert (req, history) == before


def test_dispatch_failure_propagates_unchanged_without_a_retry():
    req, _ = _pair()
    calls = []
    error = ValueError("synthetic upstream failure")

    def fail(dispatcher, tool_to_call):
        calls.append(tool_to_call)
        raise error

    with pytest.raises(ValueError) as exc:
        feedback.adapt(fail, ToolCallResult)(None, req)
    assert exc.value is error and calls == [req]


@pytest.mark.parametrize("extra", [{"other": False}, {feedback.KEY: "existing"}, {"cart_hint": "other"}])
def test_nonempty_metadata_bypasses_coaching_without_disabling_a_later_clean_render(extra):
    original, tagged = _adapted("log")
    before = deepcopy(extra)
    assert tagged.to_llm_message(extra) == original.to_llm_message(extra)
    assert tagged.to_llm_message(extra_metadata=extra) == original.to_llm_message(extra)
    assert extra == before
    assert tool_evidence.metadata_field(tagged.to_llm_message()["content"], feedback.KEY)


@pytest.mark.parametrize(
    "damage", ["id", "name", "params", "body", "status", "images", "return_code", "client_only"]
)
def test_a_changed_result_cannot_reuse_its_dispatch_time_hint(damage):
    original, tagged = _adapted()
    saved = deepcopy(original.to_client_dict())
    tagged.result = deepcopy(tagged.result)
    if damage == "id":
        tagged.tool_call_id = "different"
    elif damage == "name":
        tagged.tool_name = "kubernetes_tabular_query"
    elif damage == "params":
        tagged.result.params["jq_expr"] += " "
    elif damage == "body":
        tagged.result.data += " "
    elif damage == "status":
        tagged.result.status.value = "no_data"
    elif damage == "images":
        tagged.result.images.append("private-image")
    elif damage == "return_code":
        tagged.result.return_code = False
    else:
        # This field appears only in the client copy, never in the visible body.
        tagged.result.description = "private-client-change"
    changed = deepcopy(tagged.to_client_dict())
    assert tagged.to_llm_message() == ToolCallResult.to_llm_message(tagged)
    assert tagged.to_client_dict() == changed and original.to_client_dict() == saved


@pytest.mark.parametrize("damage", ["id", "arguments", "duplicate"])
def test_matching_tool_name_is_not_enough_to_bind_a_different_request(damage):
    request, call = _pair()
    if damage == "id":
        request.id = "different"
    elif damage == "arguments":
        request.function.arguments = json.dumps(call.result.params | {"namespace": "another"})
    else:
        request.function.arguments = '{"namespace":"another",' + request.function.arguments[1:]
    returned = feedback.adapt(_dispatch, ToolCallResult)(call, request)
    assert returned.to_llm_message() == call.to_llm_message()


@pytest.mark.parametrize("damage", ["id", "arguments", "log"])
def test_changing_the_request_during_invocation_cannot_authorize_a_hint_even_if_it_now_matches(damage):
    request, call = _pair("log" if damage == "log" else "query")
    if damage == "id":
        request.id = "wrong-before-dispatch"
    elif damage == "arguments":
        request.function.arguments = "{}"
    calls = []

    def mutate(dispatcher, tool_to_call):
        calls.append(tool_to_call)
        if damage == "log":
            tool_to_call.function.arguments = broken(replacement="")
        else:
            tool_to_call.id = call.tool_call_id
            tool_to_call.function.arguments = json.dumps(call.result.params)
        return call

    returned = feedback.adapt(mutate, ToolCallResult)(None, request)
    assert returned.to_llm_message() == call.to_llm_message() and len(calls) == 1


@pytest.mark.parametrize("damage", ["raise", "side_effect", "body"])
def test_failed_or_changed_tagged_serialization_falls_back_to_the_plain_result(monkeypatch, damage):
    original, tagged = _adapted()
    plain = original.to_llm_message()
    client = deepcopy(original.to_client_dict())
    native = ToolCallResult.to_llm_message

    def render(self, extra_metadata=None, supports_vision=True):
        message = native(self, extra_metadata, supports_vision)
        if extra_metadata:
            if damage == "raise":
                raise ValueError("private-serializer-error")
            if damage == "body":
                message["content"] += " "
            else:
                self.result.data = "private-serializer-change"
        return message

    monkeypatch.setattr(ToolCallResult, "to_llm_message", render)
    assert tagged.to_llm_message() == plain
    assert original.to_client_dict() == tagged.to_client_dict() == client


@pytest.mark.parametrize("other", [feedback, cart_feedback, endpoint_feedback, log_feedback])
def test_install_is_exclusive_in_both_directions(other):
    for first, second in ((feedback, other), (other, feedback)):

        class Dispatcher:
            def _invoke_llm_tool_call(self, tool_to_call):
                pytest.fail("installation must not invoke the tool")

        first.install(Dispatcher, ToolCallResult)
        installed = Dispatcher._invoke_llm_tool_call
        if first is feedback:
            assert installed._coach_feedback_mode == feedback.MODE
        with pytest.raises(ValueError):
            second.install(Dispatcher, ToolCallResult)
        assert Dispatcher._invoke_llm_tool_call is installed


def test_a_serializer_reusing_one_dictionary_cannot_corrupt_the_fallback_after_an_exception(monkeypatch):
    original, tagged = _adapted()
    plain = original.to_llm_message()
    native = ToolCallResult.to_llm_message
    shared = {}

    def render(self, extra_metadata=None, supports_vision=True):
        shared.clear()
        shared.update(native(self, extra_metadata, supports_vision))
        if extra_metadata:
            raise ValueError("failure after filling the temporary dictionary")
        return shared

    monkeypatch.setattr(ToolCallResult, "to_llm_message", render)
    assert tagged.to_llm_message() == plain


@pytest.mark.parametrize("when", ["prepare", "render"])
def test_an_unexpected_secondary_serializer_error_cannot_trigger_a_retry(monkeypatch, when):
    request, call = _pair()
    native = ToolCallResult.to_llm_message
    ordinary = call.to_llm_message()
    requests = []

    def counted(obj, req):
        requests.append(req)
        return obj

    def broken_formatter(self, extra_metadata=None, supports_vision=True):
        if extra_metadata:
            raise RuntimeError("alternate serializer failed")
        return native(self, extra_metadata, supports_vision)

    wrapper = feedback.adapt(counted, ToolCallResult)
    if when == "prepare":
        monkeypatch.setattr(ToolCallResult, "to_llm_message", broken_formatter)
    result = wrapper(call, request)
    if when == "render":
        assert result is not call
        monkeypatch.setattr(ToolCallResult, "to_llm_message", broken_formatter)
    assert result.to_llm_message() == ordinary
    assert requests == [request]


def test_the_original_message_error_still_propagates(monkeypatch):
    _, tagged = _adapted()

    def unavailable(*args, **kwargs):
        raise RuntimeError("primary failure")

    monkeypatch.setattr(ToolCallResult, "to_llm_message", unavailable)
    with pytest.raises(RuntimeError, match="primary failure"):
        tagged.to_llm_message()
