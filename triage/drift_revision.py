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
    query_arguments,
    query_review,
    revision_fields,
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


def _query(fn, *, source):
    kind = query_review.TOOLS.get(fn["name"])
    if not kind:
        return None
    raw = fn["arguments"]
    params = query_review._object(raw)
    if source and not params and (issue := query_arguments.diagnose(kind, raw)):
        params = issue.params
    if not params:
        return None
    optional = {"namespace": None, "field_selector": None, "label_selector": None}
    if kind == "table":
        optional["filter_pattern"] = None
    values = {**optional, **params}
    if not query_review._valid_query(kind, values):
        return None
    return kind, values


def _queries(before, after):
    old = _query(before, source=True)
    new = _query(after, source=False)
    if not old or not new:
        return None
    src, a = old
    dst, b = new
    changes, confirm = [], []
    for key in ("kind", "namespace", "field_selector", "label_selector", "filter_pattern"):
        changes.extend(_delta(key, a.get(key), b.get(key)))
    if src != dst:
        confirm.append("tool")
    if a["kind"] != b["kind"]:
        return changes, [*confirm, "projection"]
    if src == dst and a[query_review._FIELD[src]] == b[query_review._FIELD[dst]]:
        return changes, confirm
    if a.get("filter_pattern") or b.get("filter_pattern"):
        confirm.append("row_filter")
    fields = revision_fields.projection(src, a)
    updated = revision_fields.projection(dst, b)
    if not fields or not updated:
        return changes, [*confirm, "projection"]
    for field in sorted(fields.keys() | updated.keys()):
        old_count, new_count = fields.get(field), updated.get(field)
        if "unspecified" in (old_count, new_count):
            confirm.append(field)
            if old_count and new_count:
                continue
        if old_count and new_count and old_count != new_count:
            changes.append({"field": field, "change": "changed", "from": old_count, "to": new_count})
        else:
            changes.extend(_delta(field, old_count, new_count))
    return changes, confirm


def _facts(batch, issued):
    step, plan = batch.step, batch.review
    rows = [r for r in decision_drift.verified_actions(step) if r["turn"] == step["turn"]]
    own = [r["kind"] for r in rows if r["issued"] == issued]
    peers = [r for r in rows if r["issued"] != issued]
    notices = [[n.summary, n.params] for n in plan.items if n.summary["issued"] != issued]
    target = next((n for n in plan.items if n.summary["issued"] == issued), None)
    return own, [peers, notices], target


def _address_correction(result, source, remaining, replacement):
    """Compare the actual parameters, not a shape with string literals erased or defaults added."""
    if (
        result["before"] != ["repeated_address_access"]
        or result["after"]
        or result["peers_changed"]
        or result["tool_changed"]
        or replacement["name"] != "kubernetes_jq_query"
        or not source
        or remaining
        or source.params is None
    ):
        return False
    notice = source.summary
    return (
        notice["position"] == result["position"]
        and notice["category"] == "endpoint"
        and notice["reason"] == "drop_ip"
        and notice["action"] == "preview"
        and bool(notice["prior"])
        and holmes_io._same_json(source.params, query_review._object(replacement["arguments"]))
    )


def _check_function(replacement):
    _require(type(replacement) is dict and replacement.keys() == {"name", "arguments"})
    _require(all(type(v) is str and v for v in replacement.values()))


def _compare(batch, *, issued, replacement):
    """Rebind a locally checked edit to the exact slot or check a fresh replacement."""
    _require(type(issued) is int and issued > 0)
    history = batch.history
    original = batch.step
    turn, ids = dispatch_review._inventory(history)
    calls = list(history[-1]["tool_calls"])
    index = issued - (len(ids) - len(calls)) - 1
    _require(0 <= index < len(calls) and ids[calls[index]["id"]] == issued)
    previous = calls[index]["function"]
    edited = replacement if isinstance(replacement, drift_repair._Batch) else None
    if edited is not None:
        replacement = edited.history[-1]["tool_calls"][index]["function"]
    _check_function(replacement)
    calls[index] = {**calls[index], "function": replacement}
    current = [*history[:-1], {**history[-1], "tool_calls": calls}]
    if edited is None:
        edited = drift_repair._Batch(current)
    else:
        # Including every sibling, receipt, extra key and call ID. Never reuse by ordinal alone.
        _require(edited.edit == (issued, index + 1, replacement["name"], replacement["arguments"]))
        _require(holmes_io._same_json(current, edited.history))
    _require(original["turn"] == edited.step["turn"] == turn)
    prior, peers, source = _facts(batch, issued)
    now, other, remaining = _facts(edited, issued)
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
    elif previous["name"] in query_review.TOOLS:
        comparison = _queries(previous, replacement)
    if comparison is not None:
        changes, confirm = comparison
        if (
            not changes
            and confirm == ["projection"]
            and _address_correction(result, source, remaining, replacement)
        ):
            confirm = []
            result["verified_edit"] = "drop_ip"
        if (
            prior == ["metadata_path"]
            and not now
            and not result["peers_changed"]
            and not changes
            and confirm in ([], ["row_filter"])
            and previous["name"] == replacement["name"] == "kubernetes_tabular_query"
        ):
            try:
                exact = drift_repair._revision_table(batch, issued)
            except dispatch_review._INVALID:
                exact = None
            if (
                exact
                and exact.replacement
                and holmes_io._same_json(
                    query_review._object(exact.replacement["arguments"]),
                    query_review._object(replacement["arguments"]),
                )
            ):
                result["column_edit"] = "escape_revision"
        state = "partial" if "projection" in confirm else "compared"
        result.update(state=state, changes=changes, confirm=confirm)
    return result


def compare(history, *, compacted, issued, replacement):
    """Accept one function only. The host binds it to this exact prefix and issue ordinal.

    The return value describes parameter changes and detector findings. No branch is an
    approval or proof of equivalent results, including an empty change list.
    """
    try:
        _require(compacted is False)
        _check_function(replacement)
        return _compare(drift_repair._Batch(history), issued=issued, replacement=replacement)
    except dispatch_review._INVALID:
        return {"state": "invalid"}
