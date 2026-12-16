"""Use only synthetic in-memory models. The regular test environment does not need an SDK."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace
from typing import ClassVar

import pytest
from test_dispatch_draft_mixed import _mixed

from triage import dispatch_draft, dispatch_response, holmes_io

_WIRE = {"exclude_defaults": True, "exclude_unset": True, "exclude_none": True}


class _Model(SimpleNamespace):
    model_fields: ClassVar[dict] = {}
    model_extra = None

    def model_copy(self, *, deep, update=None):
        assert deep
        clone = deepcopy(self)
        vars(clone).update(update or {})
        return clone

    def model_dump(self, **kwargs):
        assert kwargs in ({}, _WIRE)

        def dump(item):
            if isinstance(item, _Model):
                return item.model_dump(**kwargs)
            if isinstance(item, list):
                return [dump(v) for v in item]
            return deepcopy(item)

        return {
            k: dump(v)
            for k, v in vars(self).items()
            if k != "model_extra" and not k.startswith("_") and not (kwargs and v is None)
        }


def _models(cls=_Model):
    messages, _ = _mixed()
    pending = messages.pop()
    calls = []
    for request in pending["tool_calls"]:
        calls.append(_Model(**{**request, "function": _Model(**request["function"])}))
    model = cls(**{**pending, "tool_calls": calls, "metadata": {"private-key": [0, False]}, "optional": None})
    return messages, model


@pytest.mark.parametrize("limited", [False, True])
def test_same_effective_calls_in_the_copy_and_both_views_without_changes_to_the_source(limited):
    history, model = _models()
    before = deepcopy(history), model.model_dump()
    result = dispatch_response.prepare(tuple(history), model, projections_only=limited)
    expected = dispatch_draft.prepare(
        [*history, model.model_dump(**_WIRE)], projections_only=limited, static_checks=True
    )
    assert result.state == expected.state == "ready" and result.positions == expected.positions
    assert result.message.model_dump(**_WIRE) == expected.message
    assert result.message.model_dump() == {**expected.message, "optional": None}
    assert result.message is not model and result.message.tool_calls is not model.tool_calls
    for i, (a, b) in enumerate(zip(model.tool_calls, result.message.tool_calls, strict=True), 1):
        assert a is not b and a.function is not b.function
        assert a.id == b.id and a.function.name == b.function.name
        assert (a.function.arguments != b.function.arguments) == (i in result.positions)
    public = repr(result) + json.dumps(result.summary())
    assert "private-" not in public and "arguments" not in public and "tool_calls" not in public
    assert dispatch_response.prepare(history, result.message, projections_only=limited).state == "unchanged"
    result.message.tool_calls[0].function.arguments = "overwritten"
    result.message.metadata["private-key"].clear()
    assert holmes_io._same_json(model.model_dump(), before[1]) and history == before[0]


def _reject(history, source):
    result = dispatch_response.prepare(history, source, projections_only=False)
    assert result.state == "invalid" and not result.positions and result.message is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("pending_approval", True),
        ("pending_frontend", False),
        ("approval_token", "private-approval"),
        ("function_call", "private-other"),
        ("custom", "private-other"),
        ("tool_call_id", "private-other"),
    ],
)
@pytest.mark.parametrize("level", ["message", "call", "function"])
def test_excluded_attributes_remain_visible_to_the_boundary(key, value, level):
    history, model = _models()
    old = model.model_dump()
    call = model.tool_calls[0]
    node = {"message": model, "call": call, "function": call.function}[level]
    node.__class__ = type("Hidden", (_Model,), {key: value})
    assert model.model_dump() == old
    _reject(history, model)


def test_a_shadow_value_is_invalid_even_if_the_attribute_and_dump_agree():
    history, model = _models()
    fn = model.tool_calls[1].function
    fn.__class__ = type("Shadowed", (_Model,), {"model_fields": {"arguments": None}})
    fn.model_extra = {"arguments": fn.arguments}
    _reject(history, model)


def test_shared_function_object_fails_before_copy():
    history, model = _models()
    model.tool_calls[0].function = model.tool_calls[1].function
    _reject(history, model)


@pytest.mark.parametrize("issue", ["role", "type", "id", "name", "arguments", "call_order", "alias", "crash"])
@pytest.mark.parametrize("wire_only", [False, True])
def test_neither_view_can_contradict_the_worker_even_before_editing(issue, wire_only):
    class Misleading(_Model):
        def model_dump(self, **kwargs):
            result = super().model_dump(**kwargs)
            if wire_only != bool(kwargs):
                return result
            first = result["tool_calls"][0]
            if issue == "role":
                result.pop("role")
            elif issue in ("type", "id"):
                first[issue] = "private-other"
            elif issue in ("name", "arguments"):
                first["function"][issue] += " "
            elif issue == "call_order":
                result["tool_calls"].reverse()
            elif issue == "alias":
                first["function"]["tool_call_id"] = "private-other"
            else:
                raise RuntimeError("private-exception")
            return result

    _reject(*_models(Misleading))


@pytest.mark.parametrize("drift", ["metadata", "omitted", "response_type", "worker_type", "worker_ref"])
def test_compare_expanded_serialization_and_object_types_too(drift):
    class Modified(_Model):
        def model_copy(self, *, deep, update=None):
            new = super().model_copy(deep=deep, update=update)
            if drift == "response_type":
                new.__class__ = _Model
            elif drift == "worker_type":
                new.tool_calls[0].__class__ = Modified
            elif drift == "worker_ref":
                new.tool_calls[0] = self.tool_calls[0]
            elif drift == "omitted":
                del new.optional
            else:
                new.metadata["private-key"][0] = False
            return new

    _reject(*_models(Modified))


@pytest.mark.parametrize("limited", [None, "true", "false", 0, 1])
def test_policy_must_be_explicit(limited):
    history, obj = _models()
    assert dispatch_response.prepare(history, obj, projections_only=limited).state == "invalid"


def test_no_tools_and_no_pending_batch_are_distinct():
    assert (
        dispatch_response.prepare([], _Model(tool_calls=None, role="assistant"), projections_only=False).state
        == "unchanged"
    )
    _reject([], _Model(role="assistant", tool_calls=[{"id": "private"}]))
    _reject([], _Model(role="tool", tool_calls=None))
