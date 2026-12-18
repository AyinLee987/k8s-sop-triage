"""Check a single planned log filter or a narrowly recoverable request. Never evaluate the pattern."""

from __future__ import annotations

from triage import holmes_io, log_retry_bounds, log_stages


def classify(params):
    """A nonempty answer needs a witness for at least one permitted include branch."""
    if not log_stages._scope(params):
        return "unsupported"
    return _classify_filters(params)


def _classify_filters(params):
    """Requires an independently validated request. Never evaluate user regexes."""
    inc, exc = params["filter"], params["exclude_filter"]
    if not (inc and exc):
        return "one"
    words = log_retry_bounds._literals(inc), log_retry_bounds._literals(exc)
    if None in words:
        return "opaque"
    if log_retry_bounds._possible(words, (True, False)):
        return "possible"
    return "contradiction"


def _warning(params, field=None):
    if classify(params) != "contradiction":
        return None
    return {"action": "verify", "source": "quoted" if field else "sent", "field": field}


def inspect(arguments):
    """Report a provable contradiction. No warning does not certify validity or matching data."""
    if type(arguments) is not str:
        return None
    try:
        params = holmes_io.parse_object(arguments)
    except (ValueError, RecursionError, OverflowError):
        from triage import log_arguments

        problem = log_arguments.diagnose(arguments)
        if problem is not None and problem.quoted:
            return _warning(problem.params, problem.key)
        return None
    return _warning(params)


def describe(info):
    prefix = "仅补双引号仍会得到空页。" if info["source"] == "quoted" else ""
    return prefix + "包含条件命中的每一行都会被排除。先确认要保留哪些行，仅扩大时间窗或增加行数无效。"


def before_dispatch(message):
    """Return one-based warning positions for one assistant batch. No tool invocation or prior state."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return ()
    batch = message.get("tool_calls")
    if not isinstance(batch, list):
        return ()
    seen, warnings = set(), []
    for position, req in enumerate(batch, 1):
        if (
            not isinstance(req, dict)
            or not isinstance(cid := req.get("id"), str)
            or not cid.strip()
            or cid in seen
            or not isinstance(fn := req.get("function"), dict)
            or not isinstance(name := fn.get("name"), str)
            or not name.strip()
        ):
            return ()
        seen.add(cid)
        if name != "fetch_pod_logs":
            continue
        if any(
            entry.get("type", "function") != "function"
            or entry.get("tool_call_id", cid) != cid
            or entry.get("name", name) != name
            or entry.get("tool_name", name) != name
            or entry.get("data") not in (None, "")
            or entry.get("images") not in (None, [])
            or {"params", "result", "tool_coach_hint", "endpoint_query_hint"}.intersection(entry)
            for entry in (req, fn)
        ):
            continue
        if warning := inspect(fn.get("arguments")):
            warnings.append({"position": position, **warning})
    return tuple(warnings)


def planned(messages, indices):
    """Map each frozen prediction to an already aligned archive. Never use an outcome in before_dispatch."""
    rows = []
    turn = 0
    for msg in messages:
        if msg["role"] != "assistant":
            continue
        turn += 1
        for info in before_dispatch(msg):
            cid = msg["tool_calls"][info["position"] - 1]["id"]
            rows.append({"call": indices[cid], "turn": turn, **info})
    return rows
