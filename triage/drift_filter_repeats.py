"""Link repeated, independently impossible include/exclude pairs before dispatch."""

from __future__ import annotations

from collections import defaultdict

from triage import decision_drift, dispatch_review, drift_prompt, query_review
from triage.dispatch_review import _require

_SCOPE = ("namespace", "pod_name", "start_time", "end_time", "limit")


def _conflicts(message, numbers):
    for position, req in enumerate(message["tool_calls"], 1):
        fn = req["function"]
        if fn["name"] != "fetch_pod_logs" or not decision_drift._impossible_log(fn):
            continue
        args = query_review._object(fn["arguments"])
        yield (args["filter"], args["exclude_filter"]), position, numbers[req["id"]], args


def _changed(a, b):
    return [key for key in _SCOPE if (key in a) != (key in b) or a.get(key) != b.get(key)]


def _latest(prefix, turn):
    """Requires the exact selected prefix. Keep this separate from same-target prior evidence."""
    decision_drift._prefix(prefix, False)
    _require(drift_prompt._clean(prefix) and drift_prompt._plain_replies(prefix))
    through, numbers = dispatch_review._inventory(prefix)
    _require(turn == through and prefix[-1].get("tool_calls"))
    pending = list(_conflicts(prefix[-1], numbers))
    result = {"turn": through, "links": []}
    if not pending or turn == 1:
        return result
    want = {key for key, *_ in pending}
    earlier = defaultdict(list)
    batches = (row for row in prefix[:-1] if row["role"] == "assistant")
    for t, m in enumerate(batches, 1):
        for key, _, n, args in _conflicts(m, numbers):
            if key in want:
                earlier[key].append((t, n, args))

    for key, position, n, args in pending:
        if not (rows := earlier.get(key)):
            continue
        # Include all tied requests at the earliest and most recent boundaries.
        # Replies, their order and any later tool result cannot select these rows.
        edges = {rows[0][0], rows[-1][0]}
        result["links"].append(
            {
                "issued": n,
                "position": position,
                "earlier_count": len(rows),
                "earlier": [
                    {"turn": t, "issued": issued, "changed": _changed(original, args)}
                    for t, issued, original in rows
                    if t in edges
                ],
            }
        )
    return result
