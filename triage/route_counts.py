"""Compare paired frontend log searches without treating text hits as requests.

Recognize a small, fixed vocabulary only. Never evaluate a regex supplied by
the report or the archived tool. An equal input count is not a snapshot ID.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

from triage import log_funnel, log_stages
from triage.holmes_io import parse_object
from triage.log_pages import (
    _envelope,
    _page_inputs,
    _time_bounds,
    archived_output,
    reviewed_events,
)
from triage.log_time import NS, timestamp_ns
from triage.request_sample import completion

# These are the kinds of request a reviewer can recognize on the visible
# line. With the exception of POST /cart the searches have no verb condition.
ROUTES = {
    "GET /": "path.:./.,.http.resp.bytes",
    "GET /product": "path.:./product/[^,]*,.http.resp.bytes",
    "GET /cart": "path.:./cart.,.http.resp.bytes",
    "POST /cart/checkout": "path.:./cart/checkout.,.http.resp.bytes",
    "POST /cart": "method.:.POST.,.http.req.path.:./cart.,.http.resp.bytes",
    "POST /setCurrency": "path.:./setCurrency.,.http.resp.bytes",
}
THREE = ".*took_ms.:[0-9]{3},"
_FILTERS = {
    prefix + suffix: (label, bool(suffix)) for label, prefix in ROUTES.items() for suffix in ("", THREE)
}
_KEYS = {
    "http.req.id",
    "http.req.method",
    "http.req.path",
    "http.resp.bytes",
    "http.resp.status",
    "http.resp.took_ms",
    "message",
    "session",
    "severity",
    "timestamp",
}


def _sample(body, args, footer, label, three):
    # Here the only line printed by the tool is a compact completion.
    # Check its method and fields independently of the text predicate.
    text = body.removeprefix(args["pod_name"] + "/server: ")
    if len(text) > 4096 or len(text.splitlines()) != 1:
        return None
    try:
        row = parse_object(text)
    except (ValueError, RecursionError):
        return None
    if (
        set(row) != _KEYS
        or row["message"] != "request complete"
        or row["severity"] != "debug"
        or not isinstance(row["http.req.id"], str)
        or not row["http.req.id"].strip()
        or any(
            type(row[k]) is not int or row[k] < 0
            for k in ("http.resp.took_ms", "http.resp.status", "http.resp.bytes")
        )
        or not (v := completion(row))
        or not (bounds := _time_bounds(args, footer, True))
        or not bounds[0] <= v.end <= bounds[1]
    ):
        return None
    route = (
        "GET /product"
        if v.method == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", v.path)
        else v.method + " " + v.path
    )
    if (
        route != label
        or (three and not 100 <= v.ms < 1000)
        or json.dumps(row, ensure_ascii=False, separators=(",", ":")) != text
        or not re.search(ROUTES[label] + (THREE if three else ""), text, re.IGNORECASE)
    ):
        return None
    return row["http.req.id"], {
        "ms": int(v.ms),
        "status": v.status,
        "also_cart": label == "POST /cart" and bool(re.search(ROUTES["GET /cart"], text, re.IGNORECASE)),
    }


def _zeroes(raw, trace, params):
    # Empty results have a separate envelope. Require the archived bytes
    # to agree with the visible page too, including the original parameters.
    stages = log_stages.inspect(raw, trace)
    if not stages:
        return
    replies = {
        m["tool_call_id"]: m["content"]
        for m in (raw.get("messages") or raw["conversation_history"])
        if m.get("role") == "tool"
    }
    for z in stages["rows"]:
        if z["service"] != "frontend" or z["stage"] != "include" or z["multiple_containers"] or z["exclude"]:
            continue
        k = z["call"]
        call = raw["tool_calls"][k - 1]
        data = call["result"].get("data")
        cid = call["tool_call_id"]
        if not (
            isinstance(data, str)
            and data.startswith("\n" + "=" * 80 + "\n")
            and replies[cid].endswith(data)
            and archived_output(call, "", data, params[k])
            and _envelope(replies[cid], data.strip(), params[k], cid, "fetch_pod_logs")
            and _time_bounds(params[k], data, True)
        ):
            continue
        yield {
            "call": k,
            "visible_from": z["visible_from"],
            "total": z["total"],
            "matched": 0,
            "available": 0,
            "shown": 0,
            "omitted": 0,
            "has_exclude": False,
        }


def _key(args):
    if (
        not isinstance(args, dict)
        or args.keys() != log_stages._FIELDS
        or args["namespace"] != "boutique"
        or not isinstance(args["pod_name"], str)
        or args.get("exclude_filter") is not None
        or args.get("limit") != 1
        or type(args.get("limit")) is not int
        or not isinstance(args.get("filter"), str)
        or args["filter"] not in _FILTERS
    ):
        return None
    start, end = timestamp_ns(args.get("start_time")), timestamp_ns(args.get("end_time"))
    if start is None or end is None or not 0 < end - start <= 86400 * NS:
        return None
    return tuple((k, v) for k, v in sorted(args.items()) if k != "filter")


def pairs(raw, trace):
    """Only one base and one three-digit query in the same absolute scope.

    Never subtract cross-call counts. An ambiguous or broken member of a
    repeated pair cannot be replaced with the convenient remaining copy.
    """
    if not isinstance(raw, dict) or not isinstance(trace, dict) or raw.get("record_only"):
        return []
    messages = raw.get("messages") or raw.get("conversation_history")
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        return []
    params = {}
    if not (events := reviewed_events(raw, trace, params)):
        return []
    groups = defaultdict(lambda: defaultdict(list))
    for e in events:
        k = e["call"]
        if (
            e.get("service") != "frontend"
            or e.get("tool") != "fetch_pod_logs"
            or not (scope := _key(params.get(k)))
        ):
            continue
        label, three = _FILTERS[params[k]["filter"]]
        groups[scope, label][three].append(k)
    if not any(len(c.get(False, [])) == len(c.get(True, [])) == 1 for c in groups.values()):
        return []
    rows = {z["call"]: z for z in log_funnel.pages(raw, trace)}
    samples = {}
    seen = {}
    conflicts = set()
    identifiers = {}
    for event, body, footer, _, args, _ in _page_inputs(raw, events, params, {"frontend"}):
        k = event["call"]
        if k in rows and _key(args) and rows[k]["shown"] == 1:
            if not (sample := _sample(body, args, footer, *_FILTERS[args["filter"]])):
                continue
            key = (args["pod_name"], sample[0])
            if seen.setdefault(key, body) != body:
                conflicts.add(key)
            samples[k] = sample[1]
            identifiers[k] = key
    for k, key in identifiers.items():
        if key in conflicts:
            samples.pop(k, None)
    rows.update({z["call"]: z for z in _zeroes(raw, trace, params) if _key(params[z["call"]])})
    result = []
    for (scope, label), calls in groups.items():
        if len(calls[False]) != 1 or len(calls[True]) != 1:
            continue
        i, j = calls[False][0], calls[True][0]
        if not samples.get(i) or j not in rows or (rows[j]["shown"] and not samples.get(j)):
            continue
        a, b = rows[i], rows[j]
        args = params[i]
        result.append(
            {
                "route": label,
                "base": a,
                "three": b,
                "base_sample": samples[i],
                "three_sample": samples.get(j),
                "window_ns": timestamp_ns(args["end_time"]) - timestamp_ns(args["start_time"]),
                "visible_from": max(a["visible_from"], b["visible_from"]),
                "same_search_scope_as_cart": (
                    label == "POST /cart"
                    and len(groups.get((scope, "GET /cart"), {}).get(False, [])) == 1
                    and bool(samples.get(groups[scope, "GET /cart"][False][0]))
                ),
            }
        )
    return sorted(result, key=lambda v: v["base"]["call"])
