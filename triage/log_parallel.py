"""Apply the pending log query separately to each verified parallel empty page.

No pooled counts, archive, tool calls or assumptions about a later snapshot.
The single-page decisions and their historical denominators remain unchanged.
"""

from __future__ import annotations

from triage import log_retry, log_retry_bounds, query_arguments, query_review


def _plain(req, reply):
    return query_arguments._unambiguous(req, reply) and all(
        part.get("images") in (None, []) and part.get("data") in (None, "")
        for part in (req, req["function"], reply)
    )


def _page(turn, current, req, reply, observation):
    base = {key: observation[key] for key in ("call", "visible_from", "kind")}
    if (
        current is None
        or observation["kind"] != "empty"
        or observation["visible_from"] > turn
        or not _plain(req, reply)
    ):
        return {**base, "state": "unverified"}
    previous = query_review._object(req["function"]["arguments"])
    try:
        result = log_retry_bounds.assess(previous, current, **{k: observation[k] for k in log_retry.COUNTERS})
    except ValueError:
        return {**base, "state": "inconsistent"}
    return {
        **base,
        "state": "zero" if result["bounds"][1] == 0 else "possible",
        "stage": observation["stage"],
        "reason": log_retry._reason(previous, current, observation, result),
        **result,
    }


def assess(messages, indices):
    """Key only scan's parallel decisions by call number. Invalid histories raise ValueError.

    A warning concerns all of the old inputs, never the live query. A missing
    decision (e.g. outstanding replies or a single prior) cannot trigger one.
    """
    if isinstance(messages, tuple):
        messages = list(messages)
    scan = log_retry.scan(messages, indices)
    steps = [row for row in scan["decisions"] if row["state"] == "parallel"]
    if not steps:
        return {}

    # scan has already bound each ID and rejected ambiguous coordinates.
    # Only prior IDs chosen at issue time can supply reply content.
    requests = {}
    replies = {}
    for msg in messages:
        if msg["role"] == "assistant":
            for req in msg.get("tool_calls") or ():
                requests[indices[req["id"]]] = req
        elif msg["role"] == "tool":
            replies[indices[msg["tool_call_id"]]] = msg
    observations = {row["call"]: row for row in scan["observations"]}
    result = {}
    for step in steps:
        call, turn, prior = step["call"], step["turn"], step["prior"]
        req = requests[call]
        current = query_review._object(req["function"]["arguments"]) if _plain(req, {}) else None
        pages = [_page(turn, current, requests[i], replies[i], observations[i]) for i in prior]
        states = {page["state"] for page in pages}
        state = next(key for key in ("unverified", "inconsistent", "possible", "zero") if key in states)
        result[call] = {
            "turn": turn,
            "prior": prior,
            "state": state,
            "warn": states == {"zero"},
            "pages": pages,
        }
    return result
