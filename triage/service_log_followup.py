"""Classify later log reads after a visible Service and member comparison.

Count positive row markers only, without pairing distinct requests or treating
an empty result, a filter or an unrelated payment message as proof of health.
"""

from __future__ import annotations

from collections import Counter

from triage import (
    cart_rpc_review,
    checkout_intervals,
    holmes_io,
    log_claim_evidence,
    log_funnel,
    log_pages,
    log_stages,
    tool_evidence,
    tool_followup,
    turn_replay,
)
from triage.boutique import SERVICES
from triage.frontend_events import app_source
from triage.log_time import timestamp_ns


def _marker(service, row, pod):
    if (
        not app_source(row)
        or row.get("severity") != "info"
        or row.get("level", "info") != "info"
        or row.get("namespace", "boutique") != "boutique"
        or any(row.get(k, pod) != pod for k in ("hostname", "pod", "pod_name"))
        or not isinstance(msg := row.get("message"), str)
    ):
        return None
    if service == "shippingservice" and timestamp_ns(row.get("timestamp")) is not None:
        for i, text in enumerate(checkout_intervals._SHIPPING):
            if msg == text:
                return ("quote_received", "quote_completed", "ship_received", "ship_completed")[i]
    if service == "paymentservice":
        if (
            row.get("hostname") != pod
            or type(row.get("pid")) is not int
            or row["pid"] <= 0
            or "timestamp" in row
            or type(row.get("time")) is not int
            or not 10**12 <= row["time"] < 10**13
        ):
            return None
        for i, text in enumerate(checkout_intervals._PAYMENT):
            if row.get("name") == ("paymentservice-server", "paymentservice-charge")[i] and msg.startswith(
                text
            ):
                return ("charge_invoked", "transaction_processed")[i]
    return None


def _markers(service, body, pod):
    counts = Counter()
    for line in body.splitlines():
        try:
            row = holmes_io.parse_object(line.removeprefix(f"{pod}/server: "))
            key = _marker(service, row, pod)
        except (ValueError, RecursionError, OverflowError):
            key = None
        counts[key or "other"] += 1
    return dict(sorted(counts.items()))


def _empty(call, params, reply):
    name = "fetch_pod_logs"
    saved = call["result"].get("data")
    if (
        not isinstance(saved, str)
        or reply.get("name") != name
        or tool_evidence.result_problem(call, params, message=reply)
    ):
        return None
    state, body = turn_replay.visible_body(params, reply, name)
    if state != "verified" or body != saved.replace("\r\n", "\n"):
        return None
    page = log_stages._visible(reply["content"], params, call["tool_call_id"])
    if page:
        return {"state": "empty", "stage": page["stage"], "total": page["total"], "matched": page["matched"]}


def _receipt(raw, event, params, requests, replies, pages):
    number = event["call"]
    call = raw["tool_calls"][number - 1]
    cid = call["tool_call_id"]
    service = event.get("service")
    reply = replies[cid]
    if (
        not event.get("boutique")
        or service not in SERVICES
        or service != log_stages._scope(params)
        or not isinstance(call["result"].get("params"), dict)
        or not log_claim_evidence._consistent(call, requests[cid], reply)
        or tool_evidence.unpack(reply.get("content"), params, cid, "fetch_pod_logs", require_echo=True)[0]
    ):
        return None
    if event["status"] == "no_data":
        return _empty(call, params, reply)
    if event["status"] != "success" or not tool_followup._verified(raw, replies, number, params):
        return None
    text = call["result"]["data"]
    totals = log_funnel.visible_totals(params, text)
    if not totals:
        return None
    if totals["multiple_containers"]:
        return {"state": "mixed"}
    if number not in pages:
        return None
    body, counts = pages[number]
    if counts[:3] != tuple(totals[k] for k in ("total", "shown", "available")):
        return None
    view = {
        "state": "checked",
        "shown": totals["shown"],
        "omitted": counts[3],
        "filtered": bool(params["filter"] or params["exclude_filter"]),
        "windowed": bool(params["start_time"] or params["end_time"]),
    }
    if service == "frontend" and (cart := cart_rpc_review.reply(params, text)):
        view["cart"] = cart["groups"]
    if service in ("shippingservice", "paymentservice"):
        view["markers"] = _markers(service, body, params["pod_name"])
    return view


def inspect(raw, trace, visible):
    if type(visible) is not int or not 1 <= visible <= trace["turns"]:
        raise ValueError("invalid service observation")
    args, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, args, conflicts=conflicts, allow_abstain=True)
    if not events:
        raise ValueError("unverified log events")
    history = holmes_io.evidence_history(raw)
    requests = {q["id"]: q for m in history for q in m.get("tool_calls") or ()}
    replies = {m["tool_call_id"]: m for m in history if m.get("role") == "tool"}
    pages = {e["call"]: (body, c) for e, body, _, c in log_pages.validated_pages(raw, events, args, SERVICES)}
    rows = []
    for event in events:
        if event["tool"] != "fetch_pod_logs" or event["turn"] < visible:
            continue
        n = event["call"]
        view = None
        if n not in conflicts and n in args:
            view = _receipt(raw, event, args[n], requests, replies, pages)
        row = {k: event[k] for k in ("call", "turn", "visible_from")}
        if view:
            row.update(service=event["service"], **view)
        else:
            row["state"] = "unverified"
        rows.append(row)
    return sorted(rows, key=lambda x: (x["turn"], x["call"]))


def summary(rows):
    stages, services, markers, states, cart = (Counter() for _ in range(5))
    for row in rows:
        states[row["state"]] += 1
        if "service" in row:
            services[row["service"]] += 1
        if "stage" in row:
            stages[row["stage"]] += 1
        if "markers" in row:
            markers.update(row["markers"])
        for key in {group["state"] for group in row.get("cart", ())}:
            cart[key] += 1
    return {
        "requests": len(rows),
        "states": dict(sorted(states.items())),
        "associated_requests": dict(sorted(services.items())),
        "empty_stage": dict(sorted(stages.items())),
        "cart_pages": dict(sorted(cart.items())),
        "markers": dict(sorted(markers.items())),
    }
