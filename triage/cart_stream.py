"""Per-invocation cart projection selection for a fresh, uncompressed Holmes loop.

The host opts in only for a trusted client using unsigned function calls.
No package patch, dispatch, signature processing or approval takes place here.
"""

from __future__ import annotations

import json
from hashlib import sha256

from triage import dispatch_response, dispatch_review, holmes_io


def _digest(messages):
    # DefaultLLM.count_tokens annotates the outer messages *after* the
    # history append. No nested field or part of a tool argument is a cache.
    plain = []
    for message in messages:
        if "token_count" not in message:
            plain.append(message)
            continue
        if type(message["token_count"]) is not int or message["token_count"] < 0:
            raise ValueError("invalid history token cache")
        plain.append({k: v for k, v in message.items() if k != "token_count"})
    payload = json.dumps(plain, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(payload.encode()).digest()


def _plain(node, allowed):
    # A provider may carry metadata outside the wire dump, including on a
    # sibling. Never transfer unknown state to an edited call with a new body.
    # Provider fields can be declared on a class without appearing in a dump.
    for key in ("signature", "thought_signature", "provider_specific_fields"):
        if key not in allowed and getattr(node, key, None) is not None:
            return False
    sources = (
        vars(node),
        node.model_extra or {},
        node.model_dump(),
        node.model_dump(**dispatch_response._WIRE),
    )
    return not getattr(node, "__pydantic_private__", None) and all(
        k in allowed or v is None for fields in sources for k, v in fields.items()
    )


def _indices(calls, offset):
    # A folded batch may be unindexed. Otherwise require consecutive
    # positions in the original choice order, both on the object and wire.
    has_index = any(hasattr(c, "index") or "index" in c.model_dump() for c in calls)
    if not has_index:
        return True
    for i, call in enumerate(calls, offset):
        values = (
            getattr(call, "index", None),
            call.model_dump().get("index"),
            call.model_dump(**dispatch_response._WIRE).get("index"),
        )
        if not all(type(v) is int and v == i for v in values):
            return False
    return True


def _consistent(message, fields, options):
    # A parent serializer can modify its children on the way to history.
    # Compare the nested dumps too, including the type of every index.
    view = message.model_dump(**options)
    if not holmes_io._same_json(view.get("provider_specific_fields"), fields):
        return False
    children = view.get("tool_calls") or []
    for call, row in zip(message.tool_calls or (), children, strict=True):
        if not holmes_io._same_json(row, call.model_dump(**options)):
            return False
        if not holmes_io._same_json(row["function"], call.function.model_dump(**options)):
            return False
    return True


def _eligible(message, *, offset=0):
    fields = getattr(message, "provider_specific_fields", None)
    if fields is not None and not (type(fields) is dict and fields == {"refusal": None}):
        return False
    return (
        _plain(message, {"role", "content", "reasoning_content", "tool_calls", "provider_specific_fields"})
        and all(_consistent(message, fields, kw) for kw in ({}, dispatch_response._WIRE))
        and _indices(message.tool_calls or (), offset)
        and all(
            getattr(message, k, None) is None or type(getattr(message, k)) is str
            for k in ("content", "reasoning_content")
        )
        and all(
            _plain(call, {"id", "function", "type", "index"}) and _plain(call.function, {"arguments", "name"})
            for call in message.tool_calls or ()
        )
    )


def _initial(messages):
    return messages is None or (
        type(messages) is list
        and all(
            type(m) is dict
            and m.get("role") in ("system", "developer", "user")
            and not m.get("tool_calls")
            and dispatch_review._PAUSED.isdisjoint(m)
            for m in messages
        )
    )


def _calls_digest(calls):
    return _digest([{"tool_calls": [c.model_dump(**dispatch_response._WIRE) for c in calls]}])


class _StreamGuard:
    """Create one selector before the stream processes approvals or repairs orphans.

    Inspect every choice before folding. Call choose once before the first append.
    A resumed, compacted or discontinuous stream cannot later become eligible.
    """

    _require_choices = False

    def __init__(
        self, messages, *, tool_decisions, frontend_tool_results, tool_number_offset, iteration_offset
    ):
        self._prefix = None
        self._pending = None
        self.position = None
        self.active = (
            tool_decisions is None
            and frontend_tool_results is None
            and type(tool_number_offset) is int
            and tool_number_offset == 0
            and type(iteration_offset) is int
            and iteration_offset == 0
            and _initial(messages)
        )

    def inspect_choices(self, response):
        """Holmes drops all but the first choice when it folds tool calls."""
        if not self.active:
            return
        try:
            choices = response.choices
            if self._pending is not None or type(choices) is not list or not choices:
                self.active = False
                return
            calls = []
            for choice in choices:
                if not _eligible(choice.message, offset=len(calls)):
                    self.active = False
                    return
                calls.extend(choice.message.tool_calls or ())
            if not _indices(calls, 0):
                self.active = False
                return
            self._pending = _calls_digest(calls)
        except Exception:  # noqa: BLE001 - leave the upstream completion untouched
            self.active = False

    def _continuous(self, history):
        if type(history) is not list:
            return False
        if self._prefix is None:
            return _initial(history)
        length, expected, cached = self._prefix
        return (
            len(history) > length
            and all(m["role"] == "tool" for m in history[length:])
            and _digest(history[:length]) == expected
            and all(history[i].get("token_count") == value for i, value in cached)
        )

    def choose(self, history, message, *, compacted, tools):
        """Return the original message by identity unless one verified copy is ready."""
        if not self.active:
            return message
        try:
            if compacted is not False or not tools or not message.tool_calls or not self._continuous(history):
                self.active = False
                return message
            # Continuity is also checked for calls that we would never edit,
            # e.g. the log request establishing the trigger for the next turn.
            pending, self._pending = self._pending, None
            if not _eligible(message) or (
                (self._require_choices or pending is not None) and pending != _calls_digest(message.tool_calls)
            ):
                self.active = False
                return message
            self._prefix = (
                len(history) + 1,
                _digest([*history, message.model_dump(**dispatch_response._WIRE)]),
                tuple((i, m["token_count"]) for i, m in enumerate(history) if "token_count" in m),
            )
            return self._select(history, message, tools)
        except Exception:  # noqa: BLE001 - do not interrupt the upstream loop on a serialization failure
            self.active = False
        return message


class CartStream(_StreamGuard):
    """One caller-backed edit at most. Inspect every choice before folding and choosing."""

    def _select(self, history, message, tools):
        if not any(t.get("function", {}).get("name") == dispatch_review._JQ for t in tools):
            return message
        if not any(c.function.name == dispatch_review._JQ for c in message.tool_calls):
            return message
        result = dispatch_response.prepare_cart(history, message, target_only=True)
        if result.state == "ready" and len(result.positions) == 1 and _eligible(result.message):
            self.position = result.positions[0]
            self.active = False
            return result.message
        return message
