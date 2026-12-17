"""Private copy of a trusted, complete assistant model before history append.

Use only in a local integration test. No patch installation, model request, tool,
worker creation or approval handling. Model methods are trusted Python code. A
copy that passes these checks is not authorization to run it.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field

from triage import dispatch_draft, dispatch_review, holmes_io, query_arguments

_WIRE = {"exclude_defaults": True, "exclude_unset": True, "exclude_none": True}


@dataclass(frozen=True)
class ResponseDraft:
    state: str
    positions: tuple[int, ...] = ()
    message: object | None = field(default=None, repr=False)

    def summary(self):
        return {"state": self.state, "positions": list(self.positions)}


def _require(ok):
    if not ok:
        raise ValueError("inconsistent assistant response")


def _check_node(node, forbidden, paths):
    # A declared field may be excluded from both dumps. An extra with the
    # same key as a declared field can also shadow the attribute in model_dump.
    fields = type(node).model_fields
    extras = node.model_extra
    _require(isinstance(fields, dict) and (extras is None or isinstance(extras, dict)))
    _require(fields.keys().isdisjoint(extras or {}))
    _require(id(node) not in paths)
    paths.add(id(node))
    for key in dispatch_review._PAUSED:
        _require(key not in fields and key not in (extras or {}) and not hasattr(node, key))
    for key in forbidden:
        _require(getattr(node, key, None) is None)


def _snapshot(response):
    paths = set()
    _check_node(response, dispatch_review._MESSAGE_FIELDS, paths)
    _require(response.role == "assistant")
    calls = response.tool_calls
    _require(calls is None or type(calls) is list)
    if calls is not None:
        paths.add(id(calls))
    for tool in calls or ():
        _check_node(tool, (*query_arguments._ALTERNATE_CALLS, "arguments", "params", "result"), paths)
        _require(
            type(tool.id) is str and type(tool.function.name) is str and type(tool.function.arguments) is str
        )
        for part in (tool, tool.function):
            _require(getattr(part, "type", "function") == "function")
            _require(getattr(part, "tool_call_id", tool.id) == tool.id)
            _require(getattr(part, "tool_name", tool.function.name) == tool.function.name)
            _require(getattr(part, "name", tool.function.name) == tool.function.name)
        _check_node(tool.function, (*query_arguments._ALTERNATE_CALLS, "function", "params", "result"), paths)

    # The first view is exactly what the pinned history append uses. Also
    # check fields suppressed by those flags and what workers will dereference.
    wire = deepcopy(response.model_dump(**_WIRE))
    full = deepcopy(response.model_dump())
    for view in (wire, full):
        _require(type(view) is dict and holmes_io._same_json(view, view))
        _require(view["role"] == "assistant" and dispatch_review._PAUSED.isdisjoint(view))
        _require(all(view.get(key) is None for key in dispatch_review._MESSAGE_FIELDS))
        dumped = view.get("tool_calls")
        _require(dumped is None or type(dumped) is list)
        for tool, row in zip(calls or (), dumped or (), strict=True):
            fn = row["function"]
            for part in (row, fn):
                _require(type(part) is dict and dispatch_review._PAUSED.isdisjoint(part))
                _require(all(part.get(k) is None for k in dispatch_review._ALTERNATE))
            _require(row.get("type", "function") == fn.get("type", "function") == "function")
            _require(row.get("arguments") is None and fn.get("function") is None)
            _require(query_arguments._unambiguous(row, {}))
            _require(holmes_io._same_json(row["id"], tool.id))
            _require(holmes_io._same_json(fn["name"], tool.function.name))
            _require(holmes_io._same_json(fn["arguments"], tool.function.arguments))
    return wire, full, paths


def _copy(response, replacements):
    calls = []
    for i, tool in enumerate(response.tool_calls, 1):
        if i in replacements:
            fn = tool.function.model_copy(deep=True, update={"arguments": replacements[i]})
            calls.append(tool.model_copy(deep=True, update={"function": fn}))
        else:
            calls.append(tool.model_copy(deep=True))
    return response.model_copy(deep=True, update={"tool_calls": calls})


def prepare(history, response, *, projections_only: bool) -> ResponseDraft:
    """Pass prior messages separately. Never supply an edited text or a stored approval."""
    if type(projections_only) is not bool:
        return ResponseDraft("invalid")

    def draft(messages):
        return dispatch_draft.prepare(messages, projections_only=projections_only, static_checks=True)

    return _prepared(history, response, draft)


def prepare_known_slice(history, response, *, api_version) -> ResponseDraft:
    """Opt in to a first-address preview only with an independently known tool binding."""
    from triage import first_address_draft

    return _prepared(history, response, lambda m: first_address_draft.prepare(m, api_version=api_version))


def prepare_ready_members(history, response, *, api_version) -> ResponseDraft:
    """Only for consumers expecting members with address lists and explicit readiness flags."""
    from triage import first_address_draft

    return _prepared(history, response, lambda m: first_address_draft.prepare_members(m, api_version=api_version))


def prepare_cart(history, response, *, target_only: bool = False) -> ResponseDraft:
    """Opt in to one caller-backed slice port addition on an unsent assistant copy."""
    from triage import cart_slice_draft

    def draft(messages):
        return cart_slice_draft.prepare(messages, target_only=target_only)

    return _prepared(history, response, draft)


def prepare_deployment(history, response, *, jq_version) -> ResponseDraft:
    """Private deployment syntax preview, limited to a known old build and a single call."""
    from triage import cart_stream, deployment_fallback

    try:
        if not cart_stream._eligible(response):
            return ResponseDraft("invalid")
        result = _prepared(history, response, lambda m: deployment_fallback.prepare(m, jq_version=jq_version))
        if result.state == "ready" and not cart_stream._eligible(result.message):
            return ResponseDraft("invalid")
        return result
    except Exception:  # noqa: BLE001 - trusted client serializers can fail with private input
        return ResponseDraft("invalid")


def _prepared(history, response, planner):
    try:
        _require(isinstance(history, (list, tuple)))
        wire, full, paths = _snapshot(response)
        draft = planner([*history, wire])
        if draft.state != "ready":
            return ResponseDraft(draft.state)
        replacements = {i: draft.message["tool_calls"][i - 1]["function"]["arguments"] for i in draft.positions}
        candidate = _copy(response, replacements)
        updated, expanded, new_paths = _snapshot(candidate)
        _require(type(candidate) is type(response) and paths.isdisjoint(new_paths))
        for old, new in zip(response.tool_calls, candidate.tool_calls, strict=True):
            _require(type(old) is type(new) and type(old.function) is type(new.function))
        _require(holmes_io._same_json(updated, draft.message))
        dispatch_draft._verify_delta(full, expanded, replacements)
        original, details, previous_paths = _snapshot(response)
        _require(paths == previous_paths)
        _require(holmes_io._same_json(wire, original) and holmes_io._same_json(full, details))
        return ResponseDraft("ready", draft.positions, candidate)
    except Exception:  # noqa: BLE001 - custom serializers may raise with private input
        return ResponseDraft("invalid")
