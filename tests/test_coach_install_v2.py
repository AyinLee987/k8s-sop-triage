"""Exercise installation and startup probes against a local synthetic dispatcher."""

import json
from copy import deepcopy

import pytest
from test_coach_adapter import ToolCallResult as EchoResult
from test_coach_query_serialization import V2, _worker
from test_coach_query_serialization import EmptyParamsResult as ToolCallResult
from test_endpoint_feedback import Result

from triage import coach_feedback as feedback


class Structured(Result):
    def __init__(self, status, params, data="", error=None, return_code=None):
        body = json.dumps(data) if isinstance(data, dict) else data
        super().__init__(status, params, body)
        self.error = error
        self.return_code = return_code


class Probe(ToolCallResult):
    def __init__(self, tool_call_id, tool_name, result, description=""):
        super().__init__(tool_call_id, tool_name, result)


def test_startup_requires_the_no_echo_query_serializer_only_in_v2():
    class Echoing(Probe):
        to_llm_message = EchoResult.to_llm_message

    feedback.check_loaded(Echoing, Structured)
    feedback.check_loaded(Probe, Structured, mode=V2)
    with pytest.raises(ValueError):
        feedback.check_loaded(Echoing, Structured, mode=V2)


@pytest.mark.parametrize("tool", ["kubernetes_tabular_query", "kubernetes_jq_query"])
def test_startup_rejects_a_lost_hint_on_either_empty_query_receipt(tool):
    dropped = []

    class Swallow(Probe):
        def to_llm_message(self, extra_metadata=None, supports_vision=True):
            if (
                self.tool_name == tool
                and self.result.params == {}
                and feedback.KEY in (extra_metadata or {})
            ):
                dropped.append(tool)
                extra_metadata = None
            return super().to_llm_message(extra_metadata, supports_vision)

    feedback.check_loaded(Swallow, Structured)
    assert not dropped
    with pytest.raises(ValueError):
        feedback.check_loaded(Swallow, Structured, mode=V2)
    assert dropped


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize("mode", [feedback.MODE, V2])
def test_installed_version_is_exclusive_and_renders_without_redispatch(kind, mode):
    request, worker, call = _worker(kind)
    original, client = call.to_llm_message(), deepcopy(call.to_client_dict())
    prior = [{"role": "user", "content": "synthetic"}]
    before = deepcopy((worker, prior))
    seen = []

    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call, history, *, tool_number):
            seen.append((self, tool_to_call, history, tool_number))
            return call

    if mode == feedback.MODE:
        feedback.install(Dispatcher, ToolCallResult)
    else:
        feedback.install(Dispatcher, ToolCallResult, mode=mode)
    installed = Dispatcher._invoke_llm_tool_call
    assert installed._coach_feedback_mode == mode
    for retry in (feedback.MODE, V2):
        with pytest.raises(ValueError):
            feedback.install(Dispatcher, ToolCallResult, mode=retry)
        assert Dispatcher._invoke_llm_tool_call is installed
    dispatcher = Dispatcher()
    returned = dispatcher._invoke_llm_tool_call(worker, prior, tool_number=7)
    shown = returned.to_llm_message()
    assert feedback.visible(request, shown, mode=mode) == (original, mode == V2)
    assert returned.to_llm_message(supports_vision=False) == shown
    assert returned.to_client_dict() == client == call.to_client_dict()
    assert original == call.to_llm_message() and (worker, prior) == before
    assert seen == [(dispatcher, worker, prior, 7)]


def test_v2_cannot_replace_a_dispatcher_bound_to_a_different_result_type():
    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call):
            pytest.fail("installation must not dispatch")

    original = Dispatcher._invoke_llm_tool_call
    with pytest.raises(ValueError):
        feedback.install(Dispatcher, EchoResult, mode=V2)
    assert Dispatcher._invoke_llm_tool_call is original


@pytest.mark.parametrize("invalid", [None, True, "tool-errors-v3", "tool-errors-v2 "])
def test_invalid_version_cannot_change_dispatch_or_pass_startup(invalid):
    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call):
            pytest.fail("configuration must not dispatch")

    original = Dispatcher._invoke_llm_tool_call
    with pytest.raises(ValueError):
        feedback.install(Dispatcher, ToolCallResult, mode=invalid)
    assert Dispatcher._invoke_llm_tool_call is original
    with pytest.raises(ValueError):
        feedback.check_loaded(Probe, Structured, mode=invalid)
