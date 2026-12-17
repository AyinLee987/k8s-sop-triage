"""Recheck a previously compared Service and EndpointSlice pair without joining different observations.

Only equivalent attempts are tracked. The latest completed repeat and
unanswered requests are reported independently. No reads are issued here.
"""

from __future__ import annotations

from triage import caller_comparison, dispatch_review, field_recheck, tool_coach


def _completed(messages, turn):
    """Exact prefix before the next decision, preserving original tool ordinals."""
    seen = 0
    for i, msg in enumerate(messages):
        if msg["role"] == "assistant":
            seen += 1
            if seen == turn + 1:
                return messages[:i]
    raise ValueError("unfinished turn")


def _changes(first, latest):
    """Compare observations, never infer object continuity, delivery or a root cause."""
    left, right = first.by_slice, latest.by_slice
    names_changed = None if left is None or right is None else left.keys() != right.keys()
    before, after = first.summary["state"], latest.summary["state"]
    return {
        "agreement_changed": None if "no_witness" in (before, after) else before != after,
        "target_port_changed": first.target[2] != latest.target[2],
        "target_tuple_changed": first.target != latest.target,
        "slice_names_changed": names_changed,
        "slice_ports_changed": left != right if names_changed is False else None,
    }


def _latest(messages, arrivals, original, repeats, first):
    turn = max((item["turn"] for side in repeats.values() for item in side["last"]), default=None)
    if turn is None:
        return None
    current = {
        side: [item for item in repeat["last"] if item["turn"] == turn] for side, repeat in repeats.items()
    }
    result = {"turn": turn, "visible_from": turn + 1, **current, "comparison": None}
    if any(len(items) > 1 for items in current.values()):
        return {**result, "state": "multiple"}
    if not all(current.values()):
        return {**result, "state": "one_side"}
    if sum(pos["turn"] == turn for pos, _, _ in arrivals) != 2:
        return {**result, "state": "extra_calls"}
    if any(items[0]["state"] != "nonempty" for items in current.values()):
        return {**result, "state": "missing_evidence"}
    latest = caller_comparison._observe(
        _completed(messages, turn),
        issued=current["slice"][0]["issued"],
        original_slice=original["slice"],
        original_service=original["service"],
    )
    if not latest or latest.summary["service_issued"] != current["service"][0]["issued"]:
        return {**result, "state": "unverified"}
    return {
        **result,
        "state": "compared",
        "comparison": latest.summary,
        "changes_from_first": _changes(first, latest),
    }


def review(messages, *, issued):
    """Reconstruct the original comparison and keep only the last matching batch.

    A later equivalent lookup of just one side supersedes an older paired
    refresh. A comparison still describes two observations from one turn,
    never an atomic snapshot or the current state of a cluster.
    """
    try:
        if type(issued) is not int or issued < 1:
            return None
        dispatch_review._inventory(messages)
        arrivals = tool_coach._arrivals(messages[:-1], latest_only=False)
        ((pos, slices, _),) = [r for r in arrivals if r[0]["issued"] == issued]
        initial = caller_comparison._observe(_completed(messages, pos["turn"]), issued=issued)
        if not initial:
            return None
        other = initial.summary["service_issued"]
        ((_, service, _),) = [r for r in arrivals if r[0]["issued"] == other]
        sources = {"slice": issued, "service": other}
        repeats = {
            side: field_recheck.review(messages, source=source) or {"pending": [], "last": []}
            for side, source in sources.items()
        }
        if not any(row["pending"] or row["last"] for row in repeats.values()):
            return None
        original = {"slice": caller_comparison._params(slices), "service": caller_comparison._params(service)}
        return {
            "source": sources,
            "pending": {side: repeat["pending"] for side, repeat in repeats.items()},
            "last": _latest(messages, arrivals, original, repeats, initial),
        }
    except dispatch_review._INVALID:
        return None
