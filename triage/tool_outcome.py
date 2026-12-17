"""Retrospective controls for ordinary investigations. Never imply that a hint was delivered."""

from __future__ import annotations

from collections import Counter

from triage import (
    coach_feedback,
    coach_followup,
    coach_recurrence,
    container_evidence,
    grading_feedback,
    holmes_io,
    query_review,
    tool_checklist,
    tool_coach,
    tool_followup,
    tool_retry_context,
    trajectory,
)


def _require(ok):
    if not ok:
        raise ValueError("cannot verify local follow-up")


def _reply(raw, requests, replies, n, params):
    """Even a matching request with a visible answer may lack a trustworthy client receipt."""
    try:
        cid = raw["tool_calls"][n - 1]["tool_call_id"]
        name = requests[cid]["function"]["name"]
        category = tool_retry_context._response(requests[cid], replies[cid], name, params)
        expected = "no_data" if name == "fetch_pod_logs" and category == "empty" else "success"
        if tool_followup._verified(raw, requests, replies, n, params, expected=expected):
            return category
    except tool_coach._INVALID:
        pass
    return "unverified"


def _links(row, check, requests, replies, raw, params, issued):
    links = []
    details = {r["call"]: r for r in check.get("followups", ())}
    for link in row["later"]:
        n = link["call"]
        cid = raw["tool_calls"][n - 1]["tool_call_id"]
        _require(row["visible_from"] <= link["turn"] < link["visible_from"])
        _require(not (link["same_preview"] and link["repeat"]))
        # Retain the recorded request as a comparison even if the reply is inconsistent.
        item = {
            k: link[k]
            for k in ("call", "turn", "visible_from", "same_preview", "repeat", "same_error", "evidence")
        }
        item["issued"] = issued[cid]
        if link["same_error"]:
            item["reply"] = "diagnostic"
        elif link["same_preview"] or link["repeat"]:
            item["reply"] = _reply(raw, requests, replies, n, params[n])
        if "query_result" in link:
            item["query_result"] = link["query_result"]
        if detail := details.get(n):
            _require(coach_followup._position(detail) == coach_followup._position(link))
            if "targets" in check:
                item["fields"] = detail["fields"]
                item["missing"] = [k for k in check["targets"] if k not in detail["fields"]]
                item["ready_label"] = detail["ready_label"]
            else:
                item["changed"] = detail["changed"]
        links.append(item)
    return sorted(links, key=lambda link: link["issued"])


def _inspect(raw):
    _require(isinstance(raw, dict) and not raw.get("record_only") and not holmes_io.tool_history_problem(raw))
    _require(not grading_feedback.verified_assignment(raw))
    history = holmes_io.history(raw)
    requests, replies = holmes_io.completed_tools(history)
    issued = {cid: i for i, cid in enumerate(requests, 1)}
    cuts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    decisions = [history[i] for i in cuts]
    _require(holmes_io.replay_counts_match(raw, len(decisions)))
    _require("result" in raw or holmes_io.supported_tool_prompt(raw))
    view = tool_checklist.inspect(raw, query_arguments=True)
    _require(view["state"] == "ready")
    checks = coach_followup._checks(view)
    # A user or system message between a reply and the next turn can
    # end the batch. A diagnostic alone does not establish a hint position.
    arrivals = {
        req["id"]: pos
        for turn in {check["visible_from"] for check in checks.values()}
        for pos, req, _ in tool_coach._arrivals(history[: cuts[turn - 1]])
    }
    calls = raw.get("tool_calls", [])
    events = trajectory.observation_events(raw)
    _require(events is not None and len(events) == len(calls) == len(requests))
    advice, functions, params = {}, {}, {}
    mode = coach_feedback.ARGUMENT_MODE
    for event in events:
        n = event["call"]
        call = calls[n - 1]
        cid = call["tool_call_id"]
        request, reply = requests[cid], replies[cid]
        functions[n] = request["function"]
        params[n] = query_review._object(functions[n].get("arguments"))
        if n not in checks or cid not in arrivals:
            continue
        _require(
            arrivals[cid]
            == {"issued": issued[cid], "turn": event["turn"], "visible_from": event["visible_from"]}
        )
        if not coach_feedback.supports_hint(request, reply, call, mode=mode):
            continue
        if coach_feedback.hint(request, reply, mode=mode):
            advice[n] = coach_followup._offer(request, reply, mode)
        elif offer := tool_coach.local_service_offer(request, reply):
            # This is an ordinary, confirmed response. No historical hint was sent.
            advice[n] = offer
    uses = Counter()
    rows = []
    for event in events:
        n = event["call"]
        if n not in advice:
            continue
        next_step = coach_followup._next(decisions, event["visible_from"], functions[n]["name"])
        row = coach_followup._link(event, events, functions, params, advice, next_step, checks[n])
        links = _links(row, checks[n], requests, replies, raw, params, issued)
        uses.update(item["call"] for item in links)
        rows.append(
            {
                **coach_followup._position(row),
                "code": row["code"],
                "issued": issued[calls[n - 1]["tool_call_id"]],
                "evidence_state": row["evidence_state"],
                "links": links,
            }
        )
    repeated = {link["call"] for row in rows for link in row["links"] if link["same_error"]}
    by_call = {row["call"]: row for row in rows}
    for current in coach_recurrence.compare(raw, rows, repeated):
        if current["source"] is not None:
            by_call[current["call"]]["recurrence"] = {
                k: current[k] for k in ("source", "target", "exact", "depth")
            }
    rows.sort(key=lambda r: (r["visible_from"], r["issued"]))
    summary = {
        "version": 1,
        "rows": rows,
        "later_calls": len(uses),
        "shared_calls": sorted(n for n, count in uses.items() if count > 1),
    }
    if snapshots := container_evidence.restrict(view.get("container_links", []), advice):
        summary["container_links"] = snapshots
    return summary


def review(raw):
    """None means the investigation is ineligible. A missing link cannot establish a missed opportunity."""
    try:
        return _inspect(raw)
    except tool_coach._INVALID:
        return None
