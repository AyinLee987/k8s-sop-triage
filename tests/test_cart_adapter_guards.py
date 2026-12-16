"""Synthetic model-message adapter checks. No Holmes instance, tool execution or saved replies."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_cart_exclusion_retry import sample
from test_cart_reply_guards import _page, _pair, _raw

from triage import cart_feedback as feedback
from triage import holmes_io, tool_evidence


class ToolCallResult:
    """Minimal model contract. Keep null arguments in the fetch_pod_logs echo."""

    model_fields = ("tool_name", "tool_call_id", "result")

    def __init__(self, tool_name, tool_call_id, result):
        self.tool_name = tool_name
        self.tool_call_id = tool_call_id
        self.result = result
        self.model_fields_set = set(self.model_fields)

    @classmethod
    def model_construct(cls, _fields_set, **fields):
        assert _fields_set == set(cls.model_fields)
        return cls(**fields)

    def to_client_dict(self):
        result = {**vars(self.result), "status": self.result.status.value}
        return {"tool_name": self.tool_name, "tool_call_id": self.tool_call_id, "result": result}

    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        header = {"tool_name": self.tool_name, "tool_call_id": self.tool_call_id, **(extra_metadata or {})}
        echo = tool_evidence._ECHO + json.dumps(self.result.params) + tool_evidence._END
        return {
            "role": "tool",
            "name": self.tool_name,
            "tool_call_id": self.tool_call_id,
            "content": echo + tool_evidence._META + json.dumps(header) + self.result.data,
        }


def _inputs(page=None):
    raw = _raw(page or sample())
    request = raw["messages"][0]["tool_calls"][0]
    saved = raw["tool_calls"][0]
    result = saved["result"]
    data = SimpleNamespace(
        status=SimpleNamespace(value=result["status"]),
        params=deepcopy(result["params"]),
        data="\n" + result["data"],
        return_code=0,
        error=None,
        images=[],
    )
    req = SimpleNamespace(id=request["id"], function=SimpleNamespace(**request["function"]))
    return req, ToolCallResult(saved["tool_name"], saved["tool_call_id"], data)


def _dispatch(call, tool_to_call):
    return call


def _tagged():
    req, call = _inputs()
    tagged = feedback.adapt(_dispatch, ToolCallResult)(call, req)
    assert tagged is not call and tool_evidence.metadata_field(tagged.to_llm_message()["content"], feedback.KEY)
    return call, tagged


@pytest.mark.parametrize("kind", ["ping", "quote", "unpaired"])
def test_only_a_model_header_changes_and_repeated_serialization_is_stable(kind):
    page = {"ping": sample(), "quote": _page(*_pair()), "unpaired": sample(limit=2)}[kind]
    req, call = _inputs(page)
    original = call.to_llm_message()
    client = deepcopy(call.to_client_dict())
    actual, hint = feedback.suggest(call.result.params, original, retry=True)
    assert actual == kind
    history = [{"synthetic": True}]
    before = deepcopy((req, history))
    invocations = []

    def invoke(dispatcher, tool_to_call, prior, **kwargs):
        invocations.append((dispatcher, tool_to_call, prior, kwargs))
        return call

    tagged = feedback.adapt(invoke, ToolCallResult)(1, req, history, tool_number=7)
    for vision in (True, False, True):
        message = tagged.to_llm_message(supports_vision=vision)
        assert message == call.to_llm_message(extra_metadata={feedback.KEY: hint}, supports_vision=vision)
        assert tool_evidence.only_hint(original, message, feedback.KEY, hint)
        assert message["content"].count(feedback.KEY) == 1
        assert feedback.suggest(call.result.params, message, retry=True) is None
    assert invocations == [(1, req, history, {"tool_number": 7})]
    assert (req, history) == before
    assert call.to_llm_message() == original
    assert call.to_client_dict() == tagged.to_client_dict() == client


def test_same_call_id_cannot_share_hints_between_independent_requests():
    run = feedback.adapt(_dispatch, ToolCallResult)
    requests = [_inputs(), _inputs(_page(*_pair()))]
    assert requests[0][0].id == requests[1][0].id
    results = [run(call, req) for req, call in requests]
    for index in (1, 0, 1):
        _, call = requests[index]
        kind, hint = feedback.suggest(call.result.params, call.to_llm_message(), retry=True)
        assert kind == ("ping", "quote")[index]
        assert results[index].to_llm_message() == call.to_llm_message({feedback.KEY: hint})


@pytest.mark.parametrize(
    "extra", [{"reserved": False}, {feedback.KEY: "existing"}, {"endpoint_query_hint": "other"}]
)
def test_incoming_metadata_is_preserved_without_stacking_or_overwriting(extra):
    call, tagged = _tagged()
    before = deepcopy((extra, call.to_client_dict()))
    assert tagged.to_llm_message(extra) == call.to_llm_message(extra)
    assert (extra, tagged.to_client_dict()) == before
    assert tool_evidence.metadata_field(tagged.to_llm_message()["content"], feedback.KEY)


@pytest.mark.parametrize(
    "damage", ["id", "tool", "status", "images", "error", "return_code", "bool_code", "params", "body"]
)
def test_changes_after_dispatch_cannot_reuse_a_previous_hint(damage):
    call, tagged = _tagged()
    client = deepcopy(call.to_client_dict())
    # Deliberately change only the returned object, even when the result was shared.
    tagged.result = deepcopy(tagged.result)
    if damage == "id":
        tagged.tool_call_id = "new-id"
    elif damage == "tool":
        tagged.tool_name = "other"
    elif damage == "status":
        tagged.result.status.value = "no_data"
    elif damage == "images":
        tagged.result.images.append("synthetic-image")
    elif damage == "error":
        tagged.result.error = "synthetic failure"
    elif damage == "return_code":
        tagged.result.return_code = 1
    elif damage == "bool_code":
        tagged.result.return_code = False
    elif damage == "params":
        tagged.result.params["limit"] += 1
    else:
        tagged.result.data += " "
    current = deepcopy(tagged.to_client_dict())
    assert tagged.to_llm_message() == ToolCallResult.to_llm_message(tagged)
    assert holmes_io._same_json(tagged.to_client_dict(), current)
    assert call.to_client_dict() == client


@pytest.mark.parametrize(
    "damage", ["request_id", "request_tool", "duplicate_argument", "result_params", "cropped"]
)
def test_ambiguous_original_call_is_not_eligible(damage):
    req, call = _inputs()
    if damage == "request_id":
        req.id = "unrelated"
    elif damage == "request_tool":
        req.function.name = "other"
    elif damage == "duplicate_argument":
        req.function.arguments = '{"limit":3,' + req.function.arguments[1:]
    elif damage == "result_params":
        call.result.params["exclude_filter"] = "other"
    else:
        call.result.data = call.result.data[:-30]
    before = deepcopy(call.to_client_dict())
    result = feedback.adapt(_dispatch, ToolCallResult)(call, req)
    assert result.to_llm_message() == call.to_llm_message()
    assert result.to_client_dict() == before


@pytest.mark.parametrize(
    "damage",
    [
        "id",
        "role",
        "status",
        "error",
        "return_code",
        "body",
        "echo",
        "extra",
        "replace",
        "duplicate",
        "missing",
        "none",
        "raise",
    ],
)
def test_untrusted_second_render_falls_back_to_clean_first_message(monkeypatch, damage):
    call, tagged = _tagged()
    client = deepcopy(call.to_client_dict())
    original = call.to_llm_message()
    native = ToolCallResult.to_llm_message
    # Simulate a serializer which reuses the same dictionary for every call.
    shared = {}

    def render(self, extra_metadata=None, supports_vision=True):
        shared.clear()
        shared.update(native(self, extra_metadata, supports_vision))
        if not extra_metadata:
            return shared
        if damage == "id":
            shared["tool_call_id"] = "changed"
        elif damage in ("role", "status", "error", "return_code"):
            shared[damage] = False if damage == "return_code" else "error"
        elif damage == "body":
            shared["content"] += " "
        elif damage == "echo":
            shared["content"] = shared["content"].replace("boutique", "elsewhere", 1)
        elif damage == "extra":
            shared.update(native(self, {**extra_metadata, "other": "untrusted"}, supports_vision))
        elif damage == "replace":
            shared.update(native(self, {feedback.KEY: "untrusted"}, supports_vision))
        elif damage == "duplicate":
            key = json.dumps(feedback.KEY)
            shared["content"] = shared["content"].replace(key, f'{key}: "untrusted", {key}', 1)
        elif damage == "missing":
            shared.update(native(self, None, supports_vision))
        elif damage == "none":
            return None
        else:
            raise ValueError("synthetic rendering error")
        return shared

    monkeypatch.setattr(ToolCallResult, "to_llm_message", render)
    assert tagged.to_llm_message() == original
    assert call.to_client_dict() == tagged.to_client_dict() == client
    assert call.to_llm_message() == original


def test_install_cannot_be_repeated_or_combined_with_other_hints():
    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call):
            return self.call

    feedback.install(Dispatcher, ToolCallResult)
    dispatcher = Dispatcher()
    req, dispatcher.call = _inputs()
    message = dispatcher._invoke_llm_tool_call(req).to_llm_message()
    assert tool_evidence.metadata_field(message["content"], feedback.KEY)
    installed = Dispatcher._invoke_llm_tool_call
    with pytest.raises(ValueError):
        feedback.install(Dispatcher, ToolCallResult)
    assert Dispatcher._invoke_llm_tool_call is installed


@pytest.mark.parametrize("marker", ["_endpoint_feedback_mode", "_log_feedback_mode"])
def test_install_refuses_other_feedback_modes(marker):
    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call):
            return self.call

    original = Dispatcher._invoke_llm_tool_call
    setattr(original, marker, "already-in-use")
    with pytest.raises(ValueError):
        feedback.install(Dispatcher, ToolCallResult)
    assert Dispatcher._invoke_llm_tool_call is original


@pytest.mark.parametrize("damage", ["id", "tool", "params", "body", "status", "images", "return_code"])
def test_a_disagreeing_client_serialization_can_only_veto_the_hint(monkeypatch, damage):
    req, call = _inputs()
    original = call.to_llm_message()
    native = ToolCallResult.to_client_dict
    before = deepcopy(native(call))

    def client(self):
        exported = deepcopy(native(self))
        result = exported["result"]
        if damage == "id":
            exported["tool_call_id"] = "other"
        elif damage == "tool":
            exported["tool_name"] = "other"
        elif damage == "params":
            result["params"]["limit"] = 8
        elif damage == "body":
            result["data"] += " "
        elif damage == "status":
            result["status"] = "error"
        elif damage == "images":
            result["images"] = ["synthetic-image"]
        else:
            result["return_code"] = False
        return exported

    monkeypatch.setattr(ToolCallResult, "to_client_dict", client)
    actual = feedback.adapt(_dispatch, ToolCallResult)(call, req)
    assert actual.to_llm_message() == original
    assert actual.to_client_dict() == client(call)
    assert native(call) == before


@pytest.mark.parametrize("key", [feedback.KEY, "endpoint_query_hint", "approval"])
def test_an_existing_header_cannot_be_used_as_a_fresh_call(monkeypatch, key):
    req, call = _inputs()
    native = ToolCallResult.to_llm_message
    original = native(call)
    _, hint = feedback.suggest(call.result.params, original, retry=True)

    def pretagged(self, extra_metadata=None, supports_vision=True):
        return native(self, {key: hint, **(extra_metadata or {})}, supports_vision)

    monkeypatch.setattr(ToolCallResult, "to_llm_message", pretagged)
    assert feedback.adapt(_dispatch, ToolCallResult)(call, req) is call


def test_dispatch_exception_is_not_converted_to_a_hint_or_retried():
    req, _ = _inputs()
    attempts = []

    def fail(dispatcher, tool_to_call):
        attempts.append(tool_to_call)
        raise RuntimeError("synthetic failure")

    with pytest.raises(RuntimeError, match="synthetic failure"):
        feedback.adapt(fail, ToolCallResult)(None, tool_to_call=req)
    assert attempts == [req]


@pytest.mark.parametrize("damage", ["params", "data", "status", "name"])
def test_a_second_render_cannot_change_the_client_even_with_a_valid_header(monkeypatch, damage):
    req, call = _inputs()
    original = call.to_llm_message()
    client = deepcopy(call.to_client_dict())
    tagged = feedback.adapt(_dispatch, ToolCallResult)(call, req)
    native = ToolCallResult.to_llm_message

    def render(self, extra_metadata=None, supports_vision=True):
        msg = native(self, extra_metadata, supports_vision)
        if extra_metadata:
            if damage == "params":
                self.result.params["limit"] += 1
            elif damage == "data":
                self.result.data += " "
            elif damage == "name":
                self.tool_name = "other"
            else:
                self.result.status.value = "error"
        return msg

    monkeypatch.setattr(ToolCallResult, "to_llm_message", render)
    assert tagged.to_llm_message() == original
    assert tagged.to_client_dict() == call.to_client_dict() == client


def test_mutating_private_tip_cannot_introduce_unverified_text():
    req, call = _inputs()
    tagged = feedback.adapt(_dispatch, ToolCallResult)(call, req)
    tagged._hint = "unverified"
    assert tagged.to_llm_message() == call.to_llm_message()
