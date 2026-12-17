"""One private payment-log draft from a checked, visible checkout window.

Never dispatch a request. Keep both the candidate and the target Pod
local. The archive order, prior grades and hidden reasoning are not inputs.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from triage import (
    cart_claim,
    clock_evidence,
    dispatch_review,
    holmes_io,
    log_pages,
    log_stages,
    query_review,
    series_coverage,
    series_window,
    service_log_followup,
    tool_coach,
    trajectory,
    turn_replay,
)
from triage.log_preview import split_output
from triage.log_time import NS, timestamp_ns

_REQUIRE = dispatch_review._require
_LOG = "fetch_pod_logs"
_PAYMENT = "paymentservice"
_CHECKOUT = "checkoutservice"


def _page(req, reply, args):
    _REQUIRE(reply["name"] == _LOG and reply.get("status", "success") == "success")
    state, body = turn_replay.visible_body(args, reply, _LOG)
    _REQUIRE(state == "verified")
    text, footer = split_output(body)
    counts = log_pages._counts(args, text, footer)
    pod = args["pod_name"]
    lines = footer.splitlines()
    _REQUIRE(counts and lines.count(f"- Pod: {pod}") == 1 and lines.count("- Namespace: boutique") == 1)
    _REQUIRE(log_pages._source(footer, args) and req["id"] == reply["tool_call_id"])
    for key in ("- Log time range: ", "- Query executed at: ", "- Log source: "):
        _REQUIRE(sum(line.startswith(key) for line in lines) == 1)
    if not args["filter"] and not args["exclude_filter"]:
        _REQUIRE(
            not any(key in line.lower() for line in lines for key in ("include filter:", "exclude filter:"))
        )
    bounds = series_window._window(args, footer)
    _REQUIRE(bounds)
    return text, counts, bounds


def _entries(text, pod, service, window):
    events = Counter()
    for raw in text.splitlines():
        line = raw.removeprefix(pod + "/server: ")
        item = clock_evidence._event(line, pod, service)
        # A server page and its application clock may disagree. Withhold a
        # template in that case, even when another entry seems to fit.
        _REQUIRE(item and window[0] <= item[0] < window[1])
        if service == _PAYMENT and item[1] == "charge":
            _REQUIRE(
                service_log_followup._marker(service, holmes_io.parse_object(line), pod) == "charge_invoked"
            )
        events[item[1]] += 1
    return events


def _read(history, period):
    payments = []
    checkout = []
    returned = {m["tool_call_id"]: i for i, m in enumerate((m for m in history if m["role"] == "tool"), 1)}
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        if fn["name"] != _LOG:
            continue
        args = query_review._object(fn["arguments"])
        if args is None:
            # A verified argument rejection cannot stand in for a payment
            # page. Never infer a target for an unparseable successful call.
            _REQUIRE(tool_coach._log(pos, req, reply))
            continue
        service = log_stages._scope(args)
        _REQUIRE(service)
        if service not in (_PAYMENT, _CHECKOUT):
            continue
        text, counts, window = _page(req, reply, args)
        ref = {"issued": pos["issued"], "returned": returned[req["id"]], "visible_from": pos["visible_from"]}
        if service == _PAYMENT:
            _REQUIRE(not args["filter"] and not args["exclude_filter"])
            _REQUIRE(args["limit"] and args["limit"] <= 200)
            _REQUIRE(_entries(text, args["pod_name"], service, window)["charge"])
            payments.append((ref, args, window))
        elif window == (
            timestamp_ns(args["start_time"]),
            timestamp_ns(args["end_time"]),
        ) and series_window._interpret(period, *window):
            checkout.append((ref, args, window, counts, text))
    return payments, checkout


def _suggest(history, period, basis, turn):
    payments, checkout = _read(history, period)
    _REQUIRE(len(checkout) == 1 and len({p[1]["pod_name"] for p in payments}) == 1)
    anchor, source, (start, end), counts, text = checkout[0]
    _REQUIRE(0 < end - start <= 15 * 60 * NS and all(window[1] < start for _, _, window in payments))
    events = _entries(text, source["pod_name"], _CHECKOUT, (start, end))
    _REQUIRE(events["place_order"] and events["paid"])
    # Reuse the most generous verified display limit. Do not import
    # the checkout predicate, which could exclude the payment markers.
    ref, previous, _ = max(payments, key=lambda p: (p[1]["limit"], p[0]["issued"]))
    candidate = {**previous, "start_time": source["start_time"], "end_time": source["end_time"]}
    _REQUIRE(log_stages._scope(candidate) == _PAYMENT)
    return tool_coach.Advice(
        {
            "turn": turn,
            "basis": basis,
            "state": "review_only",
            "template": ref,
            "anchor": anchor,
            "checkout_omitted": counts[3],
            "payments": [{**r, "before_ns": start - w[1]} for r, _, w in payments],
            "seconds": (end - start) // NS,
            "limit": candidate["limit"],
        },
        candidate,
    )


def preview(history, pending):
    """Only a full, original, unsigned pending answer can supply the interval."""
    try:
        _REQUIRE(type(history) in (list, tuple) and history and history[-1]["role"] == "tool")
        original = [*history, pending]
        _REQUIRE(holmes_io._same_json(original, original))
        messages = deepcopy(original)
        report = cart_claim._report(messages[-1])
        if not report:
            return None
        lists = list(series_coverage._lists(report))
        if len(lists) != 1 or not (period := series_window._period(report, lists[0][0])):
            return None
        root = report["root_causes"][int(lists[0][0].split(".")[1])]
        services = trajectory.object_services(root["object"])
        _REQUIRE(
            root.get("mechanism") in ("network", "app") and services and set(services) <= {_PAYMENT, _CHECKOUT}
        )
        turn, _ = dispatch_review._inventory(messages)
        first = next(i for i, row in enumerate(messages) if row["role"] == "assistant")
        _REQUIRE(all(row["role"] in ("system", "developer", "user") for row in messages[:first]))
        _REQUIRE(sum(row["role"] == "user" for row in messages[:first]) <= 1)
        _REQUIRE(all(row["role"] in ("assistant", "tool") for row in messages[first:]))
        _REQUIRE(all(row.get("tool_calls") for row in messages[first:-1] if row["role"] == "assistant"))
        offer = _suggest(messages[:-1], period, lists[0][0], turn)
        return offer if holmes_io._same_json(messages, original) else None
    except dispatch_review._INVALID:
        return None
