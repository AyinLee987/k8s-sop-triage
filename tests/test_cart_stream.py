"""Transport-independent selection at the merged response boundary."""

from copy import deepcopy

import pytest
from test_cart_slice_draft import _logs, _model
from test_dispatch_response import _WIRE

from scripts.cart_slice_dispatch import _batch
from triage import cart_stream

_TOOLS = [{"function": {"name": "kubernetes_jq_query"}}]
_ARGS = {"tool_decisions": None, "frontend_tool_results": None, "iteration_offset": 0, "tool_number_offset": 0}
_NAME = "shippingservice"


def _plain(message):
    obj = _model(message)
    del obj.other
    return obj


def _choose(stream, history, message):
    return stream.choose(history, message, compacted=False, tools=_TOOLS)


def _step(stream):
    history = _logs()
    first = _plain(history[0])
    assert _choose(stream, [], first) is first
    return history


@pytest.mark.parametrize("wrapped", (True, False))
@pytest.mark.parametrize("text", ("note", None))
def test_adopt_one_detached_message_only_after_its_own_log_turn(wrapped, text):
    stream = cart_stream.CartStream([], **_ARGS)
    history = _step(stream)
    draft = _plain(_batch(_NAME, wrapped, False))
    draft.content = text
    draft.reasoning_content = "kept"
    expected = _batch(_NAME, wrapped, True, target=_NAME)
    if text:
        expected["content"] = text
    expected["reasoning_content"] = "kept"
    before = deepcopy(history), draft.model_dump()
    result = _choose(stream, history, draft)
    assert result is not draft and result.model_dump(**_WIRE) == expected
    assert stream.position == (1 if wrapped else 2) and not stream.active
    assert _choose(stream, history, draft) is draft
    assert (history, draft.model_dump()) == before


@pytest.mark.parametrize("arg", [*list(_ARGS), "paused", "prior", "role"])
def test_resume_is_ineligible_even_if_prior_calls_were_pruned(arg):
    messages, kwargs = [], _ARGS.copy()
    if arg == "paused":
        messages = [{"role": "user", "pending_approval": False}]
    elif arg == "prior":
        messages = _logs()
    elif arg == "role":
        messages = [{"role": "assistant", "content": "earlier"}]
    else:
        kwargs[arg] = [] if _ARGS[arg] is None else 1
    gate = cart_stream.CartStream(messages, **kwargs)
    draft = _plain(_batch(_NAME, False, False))
    assert _choose(gate, _step(gate), draft) is draft
    assert not gate.active and gate.position is None


@pytest.mark.parametrize("compacted", (True, None, 0, 1, "false"))
@pytest.mark.parametrize("early", (False, True))
def test_compaction_on_any_turn_prevents_a_later_rewrite(compacted, early):
    stream = cart_stream.CartStream(None, **_ARGS)
    history = _logs()
    first = _plain(history[0])
    draft = _plain(_batch(_NAME, False, False))
    assert stream.choose([], first, compacted=compacted if early else False, tools=_TOOLS) is first
    assert stream.choose(history, draft, compacted=False if early else compacted, tools=_TOOLS) is draft
    assert not stream.active and _choose(stream, history, draft) is draft


@pytest.mark.parametrize("index", (0, 1, 2, 3, 4))
@pytest.mark.parametrize("field", ("provider_specific_fields", "thought_signature", "signature", "annotations"))
def test_unknown_metadata_anywhere_in_pending_batch_is_preserved_unedited(index, field):
    gate = cart_stream.CartStream([], **_ARGS)
    history = _step(gate)
    draft = _plain(_batch(_NAME, False, False))
    a, b = draft.tool_calls
    node = (draft, a, b, a.function, b.function)[index]
    setattr(node, field, {"private": "fixture"})
    assert _choose(gate, history, draft) is draft and gate.position is None


@pytest.mark.parametrize(
    "change", ("skipped", "assistant", "extra", "irrelevant", "terminal", "duplicate", "serialization")
)
def test_history_and_tool_checks_never_change_fallback_object(change):
    stream = cart_stream.CartStream([], **_ARGS)
    history = _logs() if change == "skipped" else _step(stream)
    draft = _plain(_batch(_NAME, False, False))
    tools = _TOOLS
    if change == "assistant":
        history[0]["content"] = "changed"
    if change == "extra":
        history.append({"role": "user", "content": "next"})
    if change == "irrelevant":
        tools = [{"function": {"name": "fetch_pod_logs"}}]
    if change == "terminal":
        tools = None
    if change == "duplicate":
        draft.tool_calls[1].id = history[1]["tool_call_id"]
    if change == "serialization":
        draft.model_dump = lambda **_: 1 / 0
    assert stream.choose(history, draft, compacted=False, tools=tools) is draft
    assert stream.position is None
    assert "private" not in repr(vars(stream))
