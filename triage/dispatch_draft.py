"""Build a private candidate for the pending assistant message, never dispatch it.

Edits are all-or-nothing within the selected policy. Other notices are
preserved. The candidate is not an assertion that the tool will succeed.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import timedelta

from triage import (
    dispatch_arguments,
    dispatch_review,
    holmes_io,
    log_arguments,
    log_envelope,
    log_retry,
    log_retry_bounds,
    log_stages,
    log_time,
    query_review,
    tool_evidence,
)


@dataclass(frozen=True)
class Draft:
    state: str
    positions: tuple[int, ...] = ()
    message: dict | None = field(default=None, repr=False)

    def summary(self):
        return {"state": self.state, "positions": list(self.positions)}


def _require(ok):
    if not ok:
        raise ValueError("inconsistent pending edit")


def _replace(text, target, params):
    """Replace just one JSON value token in a previously validated flat tool argument object."""
    original = holmes_io.parse_object(text)
    _require(original.keys() == params.keys())
    if target == "end_time":
        _require(original[target] == "null" and params[target] is None)
    else:
        _require(isinstance(params[target], str))
    _require(isinstance(original[target], str) and original[target] != params[target])
    _require(holmes_io._same_json({**original, target: params[target]}, params))
    return _splice(text, original, {target: params[target]})


def _splice(text, original, replacements):
    """Preserve every other byte, including escaped keys and whitespace, in a checked object."""
    decode = json.JSONDecoder().raw_decode
    space = re.compile(r"[ \n\t\r]*").match
    pos = space(text).end() + 1
    parts = []
    cursor = 0
    for _ in original:
        key, end = decode(text, space(text, pos).end())
        start = space(text, space(text, end).end() + 1).end()
        _, end = decode(text, start)
        if key in replacements:
            parts.extend((text[cursor:start], json.dumps(replacements[key], allow_nan=False)))
            cursor = end
        pos = space(text, end).end() + 1
    _require(replacements.keys() <= original.keys())
    return "".join([*parts, text[cursor:]])


def _rewrite(fn, item):
    params = item.params
    raw = fn["arguments"]
    category = item.summary["category"]
    if category == "anchored_log":
        _require(fn["name"] == log_retry.TOOL and log_stages._scope(params))
        previous = holmes_io.parse_object(raw)
        _require(previous["end_time"] is None and previous["start_time"].startswith("-"))
        times = {k: params[k] for k in ("start_time", "end_time")}
        first, last = (log_time.timestamp_ns(t) for t in times.values())
        _require(0 < first < last and last - first == -int(previous["start_time"]) * log_time.NS)
        text = _splice(raw, previous, times)
    elif category == "arguments":
        if item.summary["reason"] == "lookback_filter":
            _require(fn["name"] == log_retry.TOOL)
            issue = log_arguments.lookback_filter(raw)
        else:
            issue = dispatch_arguments.diagnose(fn)
        _require(issue and issue.quoted and len(issue.quoted) == len(raw) + 2)
        text = issue.quoted
    else:
        name, key = {
            "endpoint": ("kubernetes_jq_query", "jq_expr"),
            "deployment_fallback": ("kubernetes_jq_query", "jq_expr"),
            "table_columns": ("kubernetes_tabular_query", "columns"),
            "log_time": (log_retry.TOOL, "end_time"),
        }[category]
        _require(fn["name"] == name)
        text = _replace(raw, key, params)
    _require(text != raw and holmes_io._same_json(holmes_io.parse_object(text), params))
    return text


def _distinct(messages, edits):
    # The individual planners can see proposals from their own category. Verify the combined
    # batch again, including newly valid requests and previously issued but unsuccessful calls.
    for msg in messages:
        for request in msg.get("tool_calls") or ():
            fn = request["function"]
            for cid, (name, params) in edits.items():
                if request["id"] == cid or fn["name"] != name:
                    continue
                other = query_review._object(fn["arguments"])
                _require(not tool_evidence.parameters_match(name, params, other))
                _require(not tool_evidence.parameters_match(name, other, params))


def _verify_delta(original, candidate, replacements):
    """Restoring the original argument strings must recover every field, including metadata."""
    calls = list(candidate["tool_calls"])
    for position, expected in replacements.items():
        i = position - 1
        fn = calls[i]["function"]
        old = original["tool_calls"][i]["function"]["arguments"]
        _require(type(fn["arguments"]) is str and fn["arguments"] == expected and expected != old)
        calls[i] = {**calls[i], "function": {**fn, "arguments": old}}
    _require(holmes_io._same_json(original, {**candidate, "tool_calls": calls}))


def _build(messages, review, previews, static_checks, *, address_states=False):
    # Construct each edited path independently. A Python caller may have reused a function
    # object for several requests; mutating a shared dictionary would also change a sibling.
    original = messages[-1]
    # deepcopy preserves aliases within a single tree. Copy the call tree independently
    # in case a metadata field points back at this same list.
    message = {k: deepcopy(v) for k, v in original.items()}
    batch = message["tool_calls"]
    edits = {}
    replacements = {}
    for item in previews:
        row = item.summary
        index = row["position"] - 1
        request = batch[index]
        fn = request["function"]
        _require(row["action"] == "preview")
        new_fn = {**fn, "arguments": _rewrite(fn, item)}
        batch[index] = {**request, "function": new_fn}
        edits[request["id"]] = (fn["name"], item.params)
        replacements[index + 1] = new_fn["arguments"]
    candidate = [*messages[:-1], message]
    _distinct(candidate, edits)
    after = dispatch_review.plan(candidate, static_checks=static_checks, address_states=address_states)
    _check_remaining(review, after, replacements)
    _verify_delta(original, message, replacements)
    return Draft("ready", tuple(replacements), message)


def _check_remaining(review, after, replacements):
    _require(after.state == "ready" and (review.turn, review.batch_size) == (after.turn, after.batch_size))
    # Any newly exposed warning or suppressed sibling would require a fresh human decision.
    expected = tuple(n for n in review.items if n.summary["position"] not in replacements)
    for current, old in zip(after.items, expected, strict=True):
        _require(holmes_io._same_json(current.summary, old.summary))
        _require(holmes_io._same_json(current.params, old.params))


def preview_lookback_filter(messages, *, position: int) -> Draft:
    """Preview only a missing quote pair on a filter with an already open lookback.

    Do not make this an ordinary quote_log decision. Its moving time range does
    not satisfy the fixed-window receipt and adoption contracts.
    """
    review = dispatch_review.plan(messages, static_checks=True)
    if review.state == "invalid" or type(position) is not int or not 1 <= position <= review.batch_size:
        return Draft("invalid")
    item = next((n for n in review.items if n.summary["position"] == position), None)
    if not item or item.summary["reason"] != "invalid_json":
        return Draft("unchanged")
    try:
        batch = messages[-1]["tool_calls"]
        fn = batch[position - 1]["function"]
        _require(fn["name"] == log_retry.TOOL)
        problem = log_arguments.lookback_filter(fn["arguments"])
        _require(problem and problem.quoted)
        for key in ("filter", "exclude_filter"):
            pattern = problem.params[key]
            _require(not pattern or log_retry_bounds._literals(pattern))
        # _distinct checks valid siblings and all issued queries. Also reject
        # a second damaged sibling that would restore the same seven fields.
        for index, req in enumerate(batch, 1):
            if index != position and req["function"]["name"] == log_retry.TOOL:
                other = log_arguments.lookback_filter(req["function"]["arguments"])
                _require(not other or not holmes_io._same_json(problem.params, other.params))
        summary = {**item.summary, "action": "preview", "reason": "lookback_filter"}
        preview = dispatch_review.Notice(summary, problem.params)
        return _build(messages, review, [preview], static_checks=True)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError):
        return Draft("held")


def preview_open_log_end(messages, *, position: int) -> Draft:
    """Explicitly request a moving-window preview for one position in the pending batch.

    The normal draft policy never makes this intent choice. Only replace a literal
    "null" end for an existing relative lookback, with all other bytes preserved.
    """
    review = dispatch_review.plan(messages, static_checks=True)
    if review.state == "invalid" or type(position) is not int or not 1 <= position <= review.batch_size:
        return Draft("invalid")
    item = next((n for n in review.items if n.summary["position"] == position), None)
    if not item or item.summary["reason"] != "literal_end_time":
        return Draft("unchanged")
    try:
        fn = messages[-1]["tool_calls"][position - 1]["function"]
        before = holmes_io.parse_object(fn["arguments"])
        params = {**before, "end_time": None}
        _require(log_stages._scope(params) and params["start_time"] and params["start_time"].startswith("-"))
        for key in ("filter", "exclude_filter"):
            if pattern := params[key]:
                literals = log_retry_bounds._literals(pattern)
                _require(literals and all(word.strip() not in {"", "null"} for word in literals))
        preview = dispatch_review.Notice({**item.summary, "action": "preview"}, params)
        return _build(messages, review, [preview], static_checks=True)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError):
        return Draft("held")


def _require_pair_context(messages, position, params):
    for message in messages:
        for index, request in enumerate(message.get("tool_calls") or (), 1):
            fn = request["function"]
            pending = message is messages[-1]
            if fn["name"] != log_retry.TOOL or (pending and index == position):
                continue
            other = query_review._object(fn["arguments"])
            flat = log_envelope._flat(other) if other else None
            if pending:
                # Don't speculate about a second damaged call or a sibling
                # targeting this same Pod during a two-field correction.
                _require(flat and (flat["namespace"], flat["pod_name"]) != (params["namespace"], params["pod_name"]))
            if other:
                sent = {"filter": None, "exclude_filter": None, "end_time": None, **(flat or other)}
                _require(not holmes_io._same_json(sent, params))


def preview_lookback_pair(messages, *, position: int) -> Draft:
    """Explicitly confirm a filter quote pair and an open end together.

    The intermediate JSON is checked locally and never offered for dispatch.
    The original error proves neither a time failure nor a successful retry.
    """
    review = dispatch_review.plan(messages, static_checks=True)
    if review.state == "invalid" or type(position) is not int or not 1 <= position <= review.batch_size:
        return Draft("invalid")
    item = next((n for n in review.items if n.summary["position"] == position), None)
    if not item or item.summary["reason"] != "invalid_json":
        return Draft("unchanged")
    try:
        original = messages[-1]
        batch = list(original["tool_calls"])
        request = batch[position - 1]
        fn = request["function"]
        _require(fn["name"] == log_retry.TOOL)
        problem = log_arguments.lookback_pair(fn["arguments"])
        _require(problem and problem.quoted and len(problem.quoted) == len(fn["arguments"]) + 2)
        params = {**problem.params, "end_time": None}
        _require_pair_context(messages, position, params)
        batch[position - 1] = {**request, "function": {**fn, "arguments": problem.quoted}}
        intermediate = {**original, "tool_calls": batch}
        _verify_delta(original, intermediate, {position: problem.quoted})
        # The second step requires the specific time warning and verifies
        # both the corrected query and the absence of new warnings.
        draft = preview_open_log_end([*messages[:-1], intermediate], position=position)
        _require(draft.state == "ready" and draft.positions == (position,))
        expected = _replace(problem.quoted, "end_time", params)
        _verify_delta(original, draft.message, {position: expected})
        after = dispatch_review.plan([*messages[:-1], draft.message], static_checks=True)
        _check_remaining(review, after, {position})
        return draft
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError):
        return Draft("held")


def _same_interval(other, interval):
    # A possible collision under the pinned tool's default second precision
    # is enough to hold a draft. This does not establish receipt equivalence
    # under the optional fixed-ms adapter.
    def instant(value):
        if type(value) is int:
            return value * log_time.NS
        if type(value) is not str or len(value) > 1024:
            return None
        try:
            return int(value) * log_time.NS
        except ValueError:
            stamp = log_time.timestamp_ns(value)
            if stamp is None:
                return None
            # int(datetime.timestamp()) truncates towards zero.
            whole = abs(stamp) // log_time.NS * log_time.NS
            return -whole if stamp < 0 else whole

    left, right = (instant(other.get(k)) for k in ("start_time", "end_time"))
    if left is None or right is None or max(left, right) <= 0:
        return False
    if left < 0:
        left += right
    elif right < 0:
        right += left
    return (min(left, right), max(left, right)) == interval


def _require_new_window(messages, review, params, interval):
    """Veto possible repeats, without changing general evidence matching."""
    def check(other):
        if not other:
            return
        other = log_envelope._flat(other) or other
        # The tool passes these optional values with dict.get().
        normalized = {
            "filter": None,
            "exclude_filter": None,
            "limit": None,
            **other,
            "start_time": params["start_time"],
            "end_time": params["end_time"],
        }
        if holmes_io._same_json(normalized, params):
            _require(not _same_interval(other, interval))

    for message in messages:
        for req in message.get("tool_calls") or ():
            fn = req["function"]
            if fn["name"] == log_retry.TOOL:
                check(query_review._object(fn["arguments"]))
    # A pending sibling with a missing quote pair may also be previewed.
    # Never infer a successful edit for malformed requests in past batches.
    for item in review.items:
        if item.params is not None and item.summary["action"] == "preview":
            fn = messages[-1]["tool_calls"][item.summary["position"] - 1]["function"]
            if fn["name"] == log_retry.TOOL:
                check(item.params)


def preview_log_at(messages, *, position: int, as_of: str) -> Draft:
    """Freeze one eligible lookback at a caller-confirmed instant, without reading a later reply.

    Use a whole second because the pinned filter discards subsecond precision.
    This separate preview never supplies an implicit clock for normal dispatch.
    """
    last = log_time.timestamp_ns(as_of) if type(as_of) is str else None
    if last is None or last <= 0 or last % log_time.NS:
        return Draft("invalid")
    draft = preview_open_log_end(messages, position=position)
    if draft.state == "unchanged":
        draft = preview_lookback_filter(messages, position=position)
    if draft.state != "ready":
        return draft
    try:
        pending = [*messages[:-1], draft.message]
        req = draft.message["tool_calls"][position - 1]
        before = holmes_io.parse_object(req["function"]["arguments"])
        first = last + int(before["start_time"]) * log_time.NS
        if first <= 0:
            return Draft("invalid")

        def utc(value):
            return (log_time.EPOCH + timedelta(seconds=value // log_time.NS)).isoformat() + "Z"

        params = {**before, "start_time": utc(first), "end_time": utc(last)}
        check = dispatch_review.plan(pending, static_checks=True)
        _require(check.state == "ready" and all(i.summary["position"] != position for i in check.items))
        _require_new_window(pending, check, params, (first, last))
        row = {"category": "anchored_log", "action": "preview", "position": position}
        fixed = _build(pending, check, [dispatch_review.Notice(row, params)], static_checks=True)
        replacement = fixed.message["tool_calls"][position - 1]["function"]["arguments"]
        _verify_delta(messages[-1], fixed.message, {position: replacement})
        return fixed
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError):
        return Draft("held")


def prepare(messages, *, projections_only: bool = False, static_checks: bool = False) -> Draft:
    """Recompute locally. Optionally limit edits to already parseable column or address queries.

    The restricted policy leaves all quote suggestions available for a separate decision.
    It does not promise the same backend cost or authorize dispatch.
    """
    if type(projections_only) is not bool:
        return Draft("invalid")
    review = dispatch_review.plan(messages, static_checks=static_checks)
    if review.state == "invalid":
        return Draft("invalid")
    previews = [
        n
        for n in review.items
        if n.params is not None
        and (not projections_only or n.summary["category"] in ("table_columns", "endpoint"))
    ]
    if not previews:
        return Draft("unchanged")
    try:
        return _build(messages, review, previews, static_checks)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError):
        return Draft("held")
