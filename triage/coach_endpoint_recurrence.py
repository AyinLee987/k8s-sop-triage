"""Compare EndpointSlice predictions from earlier messages with subsequent verified coach hints."""

from __future__ import annotations

from collections import Counter

from triage import (
    coach_feedback,
    coach_recurrence,
    endpoint_dispatch,
    endpoint_retry,
    holmes_io,
)

_ERRORS = {"jq_index": "address_index", "jq_iterate": "port_iteration"}


def _require(ok):
    if not ok:
        raise ValueError("inconsistent endpoint history")


def _relation(source, call, requests, observations, issue):
    first, current = requests.get(source), requests.get(call)
    if not first or not current:
        return "outside"
    if first.scope != current.scope:
        return "different_scope"
    if first.selection is None or current.selection is None:
        return "unresolved"
    if first.selection != current.selection:
        return "different_filter"
    before, after = observations[source], observations[call]
    if before.get("issue") == after.get("issue") == issue:
        return "confirmed"
    if before.get("risk_only") == issue and after.get("issue") == issue:
        return "ambiguous_prior"
    if before.get("issue") == issue and after.get("risk_only") == issue:
        return "ambiguous_current"
    return "unresolved"


def _verified(raw, view):
    """Join after freezing all dispatches, including those with no subsequent error hint."""
    history = holmes_io.evidence_history(raw)
    calls = raw.get("tool_calls") or []
    indices = {c["tool_call_id"]: i for i, c in enumerate(calls, 1)}
    _require(history and len(indices) == len(calls))
    jq, frozen, _ = endpoint_dispatch.freeze(history, indices)
    scan = endpoint_retry.scan(history, indices)
    decisions = {d["call"]: d for d in scan["decisions"]}
    responses = {r["call"]: r for r in scan["observations"]}
    choices = {item["call"]: item for item in frozen}
    _require(len(frozen) == len(choices) and decisions.keys() == responses.keys() == choices.keys())
    requests = {}
    for msg in history:
        if msg["role"] == "assistant":
            for req in msg.get("tool_calls") or ():
                n = indices[req["id"]]
                if n in choices:
                    requests[n] = endpoint_retry._request(req, n, choices[n]["turn"])
    for n, choice in choices.items():
        _require(requests[n] and choice["turn"] == decisions[n]["turn"] < responses[n]["visible_from"])
        _require(choice["controls"] == decisions[n]["controls"])
        _require(all(responses[c]["visible_from"] <= choice["turn"] for c in decisions[n]["prior"]))

    hints = {r["call"]: r for r in view["rows"] if r["tool"] == "jq" and r["code"] in _ERRORS}
    rows = []
    for n, hint in hints.items():
        if n in choices:
            _require(
                hint["turn"] == choices[n]["turn"] and hint["visible_from"] == responses[n]["visible_from"]
            )
        source = hint["source"]
        if source is None:
            continue
        _require(hints[source]["code"] == hint["code"] and hints[source]["visible_from"] <= hint["turn"])
        issue = _ERRORS[hint["code"]]
        relation = _relation(source, n, requests, responses, issue)
        # An earlier same-filter hint may be a better match than the latest hint of this family.
        confirmed = [
            c
            for c in decisions.get(n, {}).get("previous_errors", ())
            if c in hints
            and hints[c]["code"] == hint["code"]
            and responses[c].get("issue") == responses[n].get("issue") == issue
        ]
        _require((source in confirmed) == (relation == "confirmed"))
        rows.append(
            {
                **{key: hint[key] for key in ("call", "source", "turn", "visible_from", "code")},
                "relation": relation,
                "confirmed": confirmed,
                "dispatch": choices.get(n),
            }
        )
    offers = {n for n, choice in choices.items() if choice["status"] == "offer"}
    return {
        "version": 1,
        "counts": {
            "jq_requests": jq,
            "slice_requests": len(choices),
            "offers": len(offers),
            "original_address_errors": sum(responses[n].get("issue") == "address_index" for n in offers),
            "recurrent_hints": len(rows),
            "confirmed_source": sum(r["relation"] == "confirmed" for r in rows),
            "confirmed_any": sum(bool(r["confirmed"]) for r in rows),
            "confirmed_any_with_offer": sum(bool(r["confirmed"]) and r["call"] in offers for r in rows),
        },
        "rows": rows,
    }


def inspect(raw, *, mode=coach_feedback.MODE):
    """Only release issue positions, controlled categories and cohort counts."""
    try:
        return _verified(raw, coach_recurrence.inspect(raw, mode=mode))
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        raise ValueError("cannot verify endpoint recurrence") from None


def summarize(views):
    counts = Counter()
    relations = Counter()
    for view in views:
        counts.update(view["counts"])
        relations.update(row["relation"] for row in view["rows"])
    return {"runs": len(views), **counts, "by_relation": dict(sorted(relations.items()))}
