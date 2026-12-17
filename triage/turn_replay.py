"""Decision-local summaries. Never import the review's conclusions or archived tool results.

Use request fields at turn and response fields only at visible_from. "verified"
means that the visible reply's envelope matches the request, not that it succeeded.
"""

from __future__ import annotations

import re

from triage import (
    holmes_io,
    log_stages,
    query_review,
    service_projection,
    tool_evidence,
    trajectory,
)


def _require(condition):
    if not condition:
        raise ValueError("ambiguous turn history")


def _name(value):
    _require(isinstance(value, str) and value.strip())
    return value


def _request(event, params, targets):
    if params is None:
        event["invalid_arguments"] = True
        return
    if event["tool"] == "boutique_pod_metrics" and (
        seconds := trajectory._integer(params.get("window_seconds"), 1, 86400)
    ):
        event["requested_window_s"] = seconds
    if event["tool"] != "fetch_pod_logs":
        return

    pod, namespace = params.get("pod_name"), params.get("namespace")
    if isinstance(pod, str) and pod.strip() and (namespace is None or isinstance(namespace, str)):
        # Only requests in transcript order allocate aliases. A parallel metrics
        # table, a later response or the order of the archive must not affect them.
        event["target"] = targets.setdefault((namespace, pod), len(targets) + 1)
        names = trajectory.services(pod)
        if len(names) == 1:
            event["service"] = names[0]
    from triage import cart_exclusion

    risk = cart_exclusion.inspect(params)
    if risk and risk["ping_overlap"]:
        event["cart_exclusion"] = True
    event["open_end"] = params.get("end_time") in (None, "")
    if (start := trajectory._integer(params.get("start_time"), -86400, 0)) is not None:
        event["start_s"] = start
    event["filtered"] = any(params.get(k) not in (None, "") for k in ("filter", "exclude_filter"))
    fields = [k for k in ("filter", "exclude_filter", "start_time", "end_time") if params.get(k) == "null"]
    if fields:
        event["literal_null"] = fields


def _numbers(event, params, body, services):
    tool = event["tool"]
    if tool == "fetch_pod_logs":
        page = log_stages.parse_page(params, body)
        if page:
            event["empty"] = {k: page[k] for k in ("total", "include", "matched", "exclude", "excluded")}
            if page["literal_include"] and page["total"] and page["matched"] == 0:
                event["before_zero_match"] = page["total"]
    elif tool == "boutique_pod_metrics":
        if params.keys() - {"window_seconds"} or (
            "window_seconds" in params and type(params["window_seconds"]) is not int
        ):
            return
        if "window_seconds" in params and "requested_window_s" not in event:
            return
        spans = re.findall(r"(?m)^(?:说明：)?窗口 = 最近约 ([0-9]{1,5}) 秒[；。]", body)
        if len(spans) == 1 and 0 < int(spans[0]) <= 86400 and trajectory._metrics(body, {}):
            event["window_s"] = int(spans[0])
    elif tool in query_review.TOOLS:
        kind = query_review.TOOLS[tool]
        data = query_review._object(body)
        if query_review._valid_query(kind, params) and query_review._classify(kind, params, data) != "unknown":
            count = data["count"] if kind == "table" else data["matches_found"]
            event["query_facts"] = {"count": count, "stderr": bool(data["stderr"])}
            if kind != "jq":
                return
            if params["kind"].lower() == "services" and (view := service_projection.summarize(params, data)):
                event["service_reply"] = service_projection.evidence(view)
                services.append((event, {r["service"]: r for r in view["items"]}))
            elif params["kind"].lower() == "endpointslices":
                from triage import endpoint_overlap

                if overlap := endpoint_overlap.summarize(params, data):
                    event["overlap_reply"] = overlap


def visible_body(params, message, name, *, replay_mode=None):
    """Check only the current reply and issued arguments. Never consult archived results."""
    text = message.get("content")
    code = message.get("return_code")
    if (
        message.get("name") not in (None, name)
        or holmes_io.reported_error(message.get("error"))
        or (
            (name in query_review.TOOLS or name == "boutique_pod_metrics")
            and message.get("status", "success") != "success"
        )
        or (name == "fetch_pod_logs" and not log_stages.reply_ok(message))
        or (code is not None and (type(code) is not int or code != 0))
    ):
        return "conflict", None
    if not isinstance(text, str) or not text.strip() or params is None:
        return "unverified", None
    issue, body = tool_evidence.unpack(text, params, message["tool_call_id"], name, replay_mode=replay_mode)
    if issue:
        return "conflict", None
    if not text.startswith(tool_evidence._ECHO) or not body.strip():
        return "unverified", None
    return "verified", body


def _response(event, params, message, name, mode, services):
    state, body = visible_body(params, message, name, replay_mode=mode)
    if body is not None:
        _numbers(event, params, body, services)
        if (
            name == "fetch_pod_logs"
            and message.get("name") == name
            and message.get("status", "success") == "success"
            and "empty" not in event
        ):
            from triage import cart_rpc_review

            if page := cart_rpc_review.reply(params, body):
                event["cart_reply"] = page
                if event.get("cart_exclusion"):
                    from triage import cart_exclusion_retry

                    if plan := cart_exclusion_retry.plan(params, body):
                        event["cart_retry"] = plan
        if "log_plan" in event and "empty" not in event:
            from triage import log_retry

            if summary := log_retry.reply(params, message, body):
                event["log_reply"] = summary
    return state


def _events(raw, trace):
    _require(isinstance(raw, dict) and isinstance(trace, dict))
    messages = holmes_io.evidence_history(raw)
    _require(messages and isinstance(messages[-1], dict) and messages[-1].get("role") == "assistant")
    turns = trace["turns"]
    _require(holmes_io.valid_counter(turns) and turns > 0)
    for key, expected in (("num_compactions", 0), ("num_llm_calls", turns)):
        if key in raw:
            _require(holmes_io.valid_counter(raw[key]) and raw[key] == expected)

    # The archive supplies only the ID-to-call mapping and tool identity.
    calls, known = raw.get("tool_calls", []), trace["events"]
    _require(isinstance(calls, list) and isinstance(known, list) and len(calls) == len(known))
    slots = {}
    for index, call in enumerate(calls, 1):
        cid = _name(call["tool_call_id"])
        _require(cid not in slots)
        slots[cid] = index, _name(call["tool_name"])

    log_plans = {}
    if any(name == "fetch_pod_logs" for _, name in slots.values()):
        from triage import log_retry

        log_plans = log_retry.plans(messages, {cid: index for cid, (index, _) in slots.items()})
    turn = 0
    targets, pending = {}, {}
    services = []
    events = [None] * len(calls)
    for message in messages:
        _require(isinstance(message, dict))
        role = message["role"]
        if role == "assistant":
            turn += 1
            requests = message.get("tool_calls")
            if requests is None:
                continue
            _require(isinstance(requests, list))
            for request in requests:
                cid = _name(request["id"])
                index, name = slots.pop(cid)
                fn = request["function"]
                _require(fn["name"] == name)
                tool = name if name in trajectory.TOOLS else "unknown"
                event = {"call": index, "turn": turn, "tool": tool}
                params = query_review._object(fn.get("arguments"))
                _request(event, params, targets)
                if index in log_plans:
                    event["log_plan"] = log_plans[index]
                pending[cid] = event, params, name
        elif role == "tool":
            event, params, name = pending.pop(_name(message["tool_call_id"]))
            event["visible_from"] = turn + 1
            # Require agreement on coordinates, never copy other trace fields.
            index = event["call"] - 1
            saved = known[index]
            _require(isinstance(saved, dict))
            for field in ("call", "turn", "visible_from", "tool"):
                _require(holmes_io._same_json(saved.get(field), event[field]))
            event["response"] = _response(
                event, params, message, name, raw.get("endpoint_feedback_mode"), services
            )
            events[index] = event
        else:
            _require(role in ("system", "user", "developer") and not message.get("tool_calls"))
    _require(turn == turns and not slots and not pending)
    if any(e["tool"] == "kubernetes_jq_query" for e in events):
        # The EndpointSlice checker reuses visible_body from this module.
        from triage import endpoint_evidence, endpoint_overlap

        for event, items in services:
            service_projection.link_conflicts(event["service_reply"], items, event["visible_from"], services)
        for event in events:
            if page := event.get("service_reply"):
                service_projection.link_callers(page, events, event["turn"], messages=messages, calls=calls)
            if overlap := event.get("overlap_reply"):
                endpoint_overlap.link_selectors(overlap, event, services)
        endpoint_evidence.annotate(
            messages,
            {call["tool_call_id"]: i for i, call in enumerate(calls, 1)},
            events,
            replay_mode=raw.get("endpoint_feedback_mode"),
        )
    return events


def project(raw, trace):
    """Build a standalone replay projection, or withhold it if turns cannot be aligned."""
    try:
        return {"available": True, "events": _events(raw, trace)}
    except (KeyError, TypeError, ValueError, RecursionError):
        return {"available": False}
