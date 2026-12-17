"""Link each verified tool hint to later requests and, separately, evidence in individual replies."""

from __future__ import annotations

from collections import Counter

from triage import (
    coach_experiment,
    coach_feedback,
    grading_feedback,
    holmes_io,
    query_review,
    tool_checklist,
    tool_coach,
    trajectory,
)


def _require(condition):
    if not condition:
        raise ValueError("cannot verify coach hint history")


def _next(decisions, visible, name):
    if visible == len(decisions):
        return "final"
    calls = decisions[visible - 1].get("tool_calls") or ()
    if any(r["function"]["name"] == name for r in calls):
        return "same_tool"
    return "other_tools" if calls else "no_tools"


def _position(event):
    return {key: event[key] for key in ("call", "turn", "visible_from")}


def _evidence(row):
    """Preserve each source's target. A nonempty response may still omit required evidence."""
    if not row:
        return "unavailable", {}
    code = row["code"]
    if code == "query_unquoted":
        # Only compare the query parameters. A reply can still be empty or contain an error.
        return "checked", {r["call"]: "query_" + r["relation"] for r in row["later"]}
    if column := row.get("column_review"):
        return "checked", {r["call"]: "columns_" + r["relation"] for r in column["later"]}
    links = {}
    if code.startswith("log_"):
        for item in row["followups"]:
            exact = "log_page" if item["exact"] else "log_changed"
            links[item["call"]] = "log_unknown" if code == "log_missing_value" else exact
    elif code in ("jq_index", "jq_iterate"):
        for item in row["followups"]:
            links[item["call"]] = "endpoint_fields" if item["fields"] == row["targets"] else "endpoint_partial"
    else:
        return "unsupported", {}
    return "checked", links


def _link(source, events, functions, params, advice, next_step, checklist):
    number = source["call"]
    offer = advice[number]
    code = offer.summary["code"]
    if checklist:
        _require(checklist["code"] == code and _position(checklist) == _position(source))
    state, links = _evidence(checklist)
    fn = functions[number]
    earlier, later = [], []
    for event in events:
        other = event["call"]
        if other == number or functions[other]["name"] != fn["name"]:
            continue
        same = offer.params is not None and holmes_io._same_json(offer.params, params[other])
        if event["turn"] < source["visible_from"]:
            # A request already sent, even when its reply arrives later, cannot follow this hint.
            if same:
                earlier.append(other)
            continue
        if params[number] is None:
            # Malformed JSON can reach a tool as {}. Never match on that lossy conversion.
            repeat = fn["arguments"] == functions[other].get("arguments")
        else:
            repeat = holmes_io._same_json(params[number], params[other])
        evidence = links.pop(other, "none")
        if same or repeat or evidence != "none":
            later.append(
                {
                    **_position(event),
                    "repeat": repeat,
                    "same_error": repeat and other in advice and advice[other].summary["code"] == code,
                    "same_preview": same,
                    "outer_status": event["status"],
                    "evidence": evidence,
                }
            )
    _require(not links)
    action = offer.summary["action"]
    if code == "query_unquoted":
        # The serializer observes a single reply. Reconstruct the decision from requests
        # already issued by this cutoff, even pending ones or ones whose replies failed.
        if earlier:
            action = "verify"
        if checklist:
            checked = {r["call"]: r for r in checklist["later"]}
            for link in later:
                if seen := checked.get(link["call"]):
                    _require(_position(link) == _position(seen))
                    _require(link["same_preview"] == (seen["relation"] == "exact"))
                    link["query_result"] = seen["category"]
    return {
        **_position(source),
        "code": code,
        "action": action,
        "next": next_step,
        "evidence_state": state,
        "earlier": earlier,
        "later": later,
    }


def _offer(request, reply, mode):
    """Reconstruct the comparison key from one original pair. This does not authorize a retry."""
    pair = [{"role": "assistant", "tool_calls": [request]}, reply]
    offers = tool_coach.advise(pair, service_evidence=False)
    if not offers and mode == coach_feedback.ARGUMENT_MODE:
        offers = tool_coach.advise_query_arguments(pair)
    (offer,) = offers
    return offer


def _checks(view):
    checks = {r["call"]: r for r in view["rows"]}
    if "query_arguments" in view:
        for item in view["query_arguments"]["rows"]:
            _require(item["call"] not in checks)
            checks[item["call"]] = {**item, "code": "query_unquoted"}
    return checks


def _audit(raw, mode):
    _require(isinstance(raw, dict) and not raw.get("record_only") and not holmes_io.problem(raw))
    fields = grading_feedback.verified_assignment(raw)
    _require(mode in coach_feedback.MODES and fields.get(coach_experiment.MODE) == mode)
    count = fields[coach_experiment.COUNT]
    history = holmes_io.history(raw)
    calls = raw.get("tool_calls", [])
    decisions = [m for m in history if m["role"] == "assistant"]
    result = {
        "version": 1,
        "turns": len(decisions),
        "calls": len(calls),
        "hints": count,
        "later_calls": 0,
        "shared_calls": [],
        "rows": [],
    }
    if not count:
        return result

    events = sorted(trajectory.observation_events(raw), key=lambda r: (r["turn"], r["call"]))
    requests = {r["id"]: r for m in decisions for r in m.get("tool_calls") or ()}
    replies = {m["tool_call_id"]: m for m in history if m["role"] == "tool"}
    advice, functions, params = {}, {}, {}
    for event in events:
        number = event["call"]
        cid = calls[number - 1]["tool_call_id"]
        request = requests[cid]
        functions[number] = request["function"]
        params[number] = query_review._object(functions[number].get("arguments"))
        if coach_feedback.marked(replies[cid]):
            clean, tagged = coach_feedback.visible(request, replies[cid], mode=mode)
            _require(tagged)
            advice[number] = _offer(request, clean, mode)
    _require(len(advice) == count)

    checks = _checks(tool_checklist.inspect(raw, query_arguments=mode == coach_feedback.ARGUMENT_MODE))
    uses = Counter()
    for event in events:
        number = event["call"]
        if number not in advice:
            continue
        next_step = _next(decisions, event["visible_from"], functions[number]["name"])
        row = _link(event, events, functions, params, advice, next_step, checks.get(number))
        uses.update(link["call"] for link in row["later"])
        result["rows"].append(row)
    result["rows"].sort(key=lambda r: (r["visible_from"], r["turn"], r["call"]))
    result["later_calls"] = len(uses)
    result["shared_calls"] = sorted(n for n, seen in uses.items() if seen > 1)
    return result


def audit(raw, *, mode=coach_feedback.MODE):
    """Only disclose controlled categories and positions. Correspondence is not evidence of intent."""
    try:
        return _audit(raw, mode)
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        raise ValueError("cannot verify coach hint history") from None
