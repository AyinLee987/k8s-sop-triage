"""Describe later reads of a named Pod without claiming recovery, intent or causation."""

from __future__ import annotations

from triage import (
    decision_recovery,
    log_filter_guard,
    log_retry_bounds,
    log_stages,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)

_TOOL = "fetch_pod_logs"


def _empty(args, reply):
    if reply.get("name") != _TOOL or reply.get("status", "no_data") != "no_data":
        return None
    state, text = turn_replay.visible_body(args, reply, _TOOL)
    if state != "verified" or not (page := log_stages.parse_page(args, text)):
        return None
    if log_filter_guard._classify_filters(args) == "contradiction" and page["matched"] != page["excluded"]:
        return None
    return page


def _query(args, original):
    if not args["filter"] and not args["exclude_filter"]:
        selection = "cleared"
    elif log_filter_guard._classify_filters(args) == "contradiction":
        selection = "impossible"
    else:
        selection = "other"
    before = tuple(original[k] or None for k in ("start_time", "end_time"))
    after = tuple(args[k] or None for k in ("start_time", "end_time"))
    if not after[0]:
        clock = "removed" if before[0] else "unbounded"
    elif before != after:
        clock = "changed"
    elif not after[1]:
        clock = "rolling"
    else:
        clock = "same_fixed_request"
    return {"filters": selection, "window": clock, "limit_changed": args["limit"] != original["limit"]}


def _observed(args, reply, source):
    if empty := _empty(args, reply):
        return {
            "state": "empty",
            "stage": empty["stage"],
            "multiple_containers": empty["multiple_containers"],
            "after_text": empty["matched"] - empty["excluded"],
        }
    if any(args[k] and not log_retry_bounds._literals(args[k]) for k in ("filter", "exclude_filter")):
        return None
    facts = decision_recovery._visible_rows(args, reply, original=source)
    return {"state": "rows", **facts} if facts else None


def _index(messages):
    # Include requests still awaiting a response. Decide what was attempted
    # independently of whether that attempt eventually produced a usable page.
    sent = {}
    turn = number = 0
    for msg in messages:
        if msg["role"] != "assistant":
            continue
        turn += 1
        for req in msg.get("tool_calls") or ():
            number += 1
            fn = req["function"]
            if fn["name"] != _TOOL:
                continue
            # Match the full effective echo on receipt. A pending attempt
            # is not a page and cannot establish that any rows were shown.
            args = log_stages.log_parameters(query_review._object(fn["arguments"]))
            if log_stages.followup_service(args):
                sent[number] = (turn, args)
    arrived = {
        pos["issued"]: (pos["visible_from"], reply)
        for pos, req, reply in tool_coach._arrivals(messages, latest_only=False)
        if pos["issued"] in sent and tool_retry_context._plain(req, reply)
    }
    return sent, arrived


def _first(rows, field):
    if not rows:
        return []
    earliest = min(r[field] for r in rows)
    return [r["issued"] for r in rows if r[field] == earliest]


def _later(sent, arrived, original, visible):
    source = decision_recovery._literal(original["filter"])
    for n, (turn, args) in sent.items():
        if turn < visible or any(args[k] != original[k] for k in ("namespace", "pod_name")):
            continue
        item = {"issued": n, "turn": turn, **_query(args, original)}
        if n in arrived:
            when, reply = arrived[n]
            if observation := _observed(args, reply, source):
                item["page"] = {"visible_from": when, **observation}
        yield item


def latest(history, turn):
    """Only evidence that just arrived. Called after the complete batch was checked."""
    for msg in reversed(history):
        if msg["role"] != "tool":
            return []
        if msg.get("name") == _TOOL:
            break
    else:
        return []
    sent, arrived = _index(history)
    latest_pages = {n: pair for n, pair in arrived.items() if pair[0] == turn}
    if not latest_pages:
        return []
    updates = []
    for n, (issued_at, original) in sent.items():
        # The index already checked the supported namespace and service.
        if (
            n not in arrived
            or len(original["pod_name"]) > 63
            or log_filter_guard._classify_filters(original) != "contradiction"
        ):
            continue
        visible, reply = arrived[n]
        if not (empty := _empty(original, reply)):
            continue
        if visible == turn:
            updates.append(
                {
                    "source": n,
                    "issued": n,
                    "turn": issued_at,
                    "visible_from": turn,
                    "state": "origin",
                    **{k: empty[k] for k in ("total", "matched", "excluded", "multiple_containers")},
                }
            )
            continue
        recent = {i: sent[i] for i in latest_pages}
        for row in _later(recent, latest_pages, original, visible):
            if page := row.pop("page", None):
                updates.append({"source": n, **row, **page})
    return updates


def collect(messages, events):
    """Only use validated decision prefixes and independently rechecked empty replies."""
    sources = [e for e in events if e["kind"] == "empty_by_construction"]
    if not sources:
        return []
    sent, arrived = _index(messages)
    checks = []
    for event in sources:
        n = event["issued"]
        if n not in arrived:
            continue
        turn, original = sent[n]
        visible, reply = arrived[n]
        if turn != event["turn"] or log_filter_guard._classify_filters(original) != "contradiction":
            continue
        empty = _empty(original, reply)
        if not empty:
            continue
        after = list(_later(sent, arrived, original, visible))
        pages = [
            {"issued": r["issued"], **r["page"]} for r in after if r.get("page", {}).get("state") == "rows"
        ]
        checks.append(
            {
                "issued": n,
                "turn": turn,
                "visible_from": visible,
                **{k: empty[k] for k in ("total", "matched", "excluded", "multiple_containers")},
                "later": after,
                "first_query": _first(after, "turn"),
                "first_rows": _first(pages, "visible_from"),
                "first_match": _first([p for p in pages if p["original_hits"]], "visible_from"),
            }
        )
    return checks
