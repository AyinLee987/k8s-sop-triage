"""Compare one host-bound proposed function with a specific unsigned draft, never dispatch it."""

from __future__ import annotations

from triage import (
    decision_drift,
    dispatch_review,
    drift_repair,
    holmes_io,
    log_arguments,
    log_retry,
    log_stages,
    query_review,
)
from triage.dispatch_review import _require

_LOG = log_retry.TOOL
_OPTIONAL = dict.fromkeys(("start_time", "end_time", "limit", "filter", "exclude_filter"))
_FIELDS = ("namespace", "pod_name", "start_time", "end_time", "limit", "filter", "exclude_filter")


def _delta(field, original, proposed):
    if holmes_io._same_json(original, proposed):
        return []
    if original is None:
        change = "added"
    elif proposed is None:
        change = "removed"
    else:
        change = "changed"
    return [{"field": field, "change": change}]


def _log_params(params):
    if not params:
        return None
    complete = {**_OPTIONAL, **params}
    if log_stages._request_fields(complete) and decision_drift._namespace(complete["namespace"]):
        return complete
    return None


def _logs(before, after):
    text = before["arguments"]
    old = _log_params(query_review._object(text))
    new = _log_params(query_review._object(after["arguments"]))
    unknown = set()
    if not old and (issue := log_arguments.diagnose(text) or log_arguments.lookback_filter(text)):
        old = _log_params(issue.params)
        if issue.quoted is None:
            # The diagnostic uses a sentinel to validate the other fields. Never
            # equate an absent value with a user's request to remove the filter.
            unknown.add(issue.key)
    if not old or not new:
        return None
    changes = []
    confirm = []
    for key in _FIELDS:
        if key in unknown or (key in ("start_time", "end_time") and old[key] == "null"):
            confirm.append(key)
        else:
            changes.extend(_delta(key, old[key], new[key]))
    return changes, confirm


def _facts(history, step, issued):
    rows = [r for r in decision_drift.verified_actions(step) if r["turn"] == step["turn"]]
    own = [r["kind"] for r in rows if r["issued"] == issued]
    peers = [r for r in rows if r["issued"] != issued]
    plan = dispatch_review.plan(history, address_states=True)
    _require(plan.state == "ready")
    notices = [[n.summary, n.params] for n in plan.items if n.summary["issued"] != issued]
    return own, [peers, notices]


def compare(history, *, compacted, issued, replacement):
    """Accept one function only. The host binds it to this exact prefix and issue ordinal.

    The return value describes parameter changes and detector findings. No branch is an
    approval or proof of equivalent results, including an empty change list.
    """
    try:
        _require(compacted is False and type(issued) is int and issued > 0)
        _require(type(replacement) is dict and replacement.keys() == {"name", "arguments"})
        _require(all(type(v) is str and v for v in replacement.values()))
        original = drift_repair._step(history)
        turn, ids = dispatch_review._inventory(history)
        calls = list(history[-1]["tool_calls"])
        index = issued - (len(ids) - len(calls)) - 1
        _require(0 <= index < len(calls) and ids[calls[index]["id"]] == issued)
        previous = calls[index]["function"]
        # Retain the slot and sibling order for a local, hypothetical recheck only.
        calls[index] = {**calls[index], "function": replacement}
        current = [*history[:-1], {**history[-1], "tool_calls": calls}]
        revised = drift_repair._step(current)
        _require(original["turn"] == revised["turn"] == turn)
        prior, peers = _facts(history, original, issued)
        now, other = _facts(current, revised, issued)
        result = {
            "state": "unresolved",
            "turn": turn,
            "issued": issued,
            "position": index + 1,
            "before": prior,
            "after": now,
            "peers_changed": not holmes_io._same_json(peers, other),
            "tool_changed": previous["name"] != replacement["name"],
        }
        comparison = None
        if previous["name"] == replacement["name"] == _LOG:
            comparison = _logs(previous, replacement)
        if comparison is not None:
            changes, confirm = comparison
            result.update(state="compared", changes=changes, confirm=confirm)
        return result
    except dispatch_review._INVALID:
        return {"state": "invalid"}
