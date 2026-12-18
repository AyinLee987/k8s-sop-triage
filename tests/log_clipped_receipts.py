"""Check intact completions after truncation and independent earlier observations.

Run with python -B -I -S tests/log_clipped_receipts.py. Positions are one-based
within a trace. Earlier means application time within the original window and
before the first delivered completion. It says nothing about dispatch order.
The clocks, container instances and inputs of two queries may differ. Other
pages cannot distinguish truncation losses from rows omitted at selection.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_handoff_replay as handoff

from triage import (
    frontend_events,
    holmes_io,
    log_funnel,
    log_pages,
    log_preview,
    log_retry_bounds,
    log_severity,
    log_stages,
    log_time,
    turn_replay,
)

audit = handoff.audit
_require = handoff._require
_CODES = ("1xx", "2xx", "3xx", "4xx", "5xx")
_ROUTES = {
    ("GET", "/"): "home",
    ("GET", "/cart"): "view_cart",
    ("POST", "/cart"): "add_cart",
    ("POST", "/cart/checkout"): "checkout",
    ("POST", "/setCurrency"): "currency",
    ("GET", "/_healthz"): "health",
}


def _route(obj):
    key = obj["http.req.method"], obj["http.req.path"]
    if key[0] == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", key[1]):
        return "product"
    return _ROUTES.get(key, "other")


def _matches(params, line):
    """Require a literal inclusion witness. Never execute an archived regex."""
    branches = params["filter"].split("|")
    _require(
        all(
            re.fullmatch(r"[a-zA-Z0-9_ .:/-]+(?:\.\*[a-zA-Z0-9_ .:/-]+)?", s)
            for s in branches
        )
    )
    words = [s.lower() for s in branches if log_retry_bounds._literals(s)]
    excluded = params["exclude_filter"]
    veto = log_retry_bounds._literals(excluded) if excluded else ()
    _require(words and veto is not None)
    text = line.lower()
    return any(s in text for s in words) and not any(s in text for s in veto)


def _read(row, call, replies):
    """Use the actual tool message after the handoff verified its archive link."""
    params = call["result"]["params"]
    reply = replies[call["tool_call_id"]]
    state, text = turn_replay.visible_body(params, reply, "fetch_pod_logs")
    _require(state == "verified" and log_stages._request_service(params) == "frontend")
    body, footer = log_preview.split_output(text)
    bounds = log_pages._time_bounds(params, footer, require_closed=True)
    _require(
        log_pages.archived_output(call, body, footer, params)
        and log_pages._source(footer, params)
        and bounds
        and None not in bounds[:2]
    )
    lines = body.splitlines()
    if clip := row.get("clipping"):
        _require(
            row["state"] == "unverified"
            and log_funnel.clipped_display(params, text) == clip
            and lines.pop(0) == log_preview.TRUNCATION_PREFIX
            and len(lines) == clip["delivered"]
        )
    else:
        page = log_funnel._formatted_totals(params, text)
        _require(
            page
            and not page["multiple_containers"]
            and len(lines) == page["shown"] == row["shown"]
        )
    return params, bounds[:2], lines


def _events(params, bounds, lines, stats, *, target_window=None):
    """Keep request IDs and the original strings local for exact deduplication."""
    completions = {}
    previous = 0
    for line in lines:
        if not line.lstrip().startswith("{"):
            stats["unclassified"] += 1
            continue
        obj = holmes_io.parse_object(line)
        stamp = log_time.timestamp_ns(obj.get("timestamp"))
        _require(
            frontend_events.app_source(obj)
            and obj.get("namespace", params["namespace"]) == params["namespace"]
            and all(
                obj.get(k, params["pod_name"]) == params["pod_name"]
                for k in ("pod", "pod_name")
            )
            and stamp
            and bounds[0] <= stamp <= bounds[1]
            and stamp > previous
        )
        previous = stamp
        level = log_severity._group(line)
        _require(level in ("other", "alert"))
        stats["alerts"] += level == "alert"
        if level == "alert" and target_window:
            stats["alerts_before_target"] += stamp < target_window[0]
            stats["alerts_in_target"] += target_window[0] <= stamp <= target_window[1]
        if obj.get("message") != "request complete":
            continue
        key = obj.get("http.req.id")
        status = obj.get("http.resp.status")
        _require(
            isinstance(key, str)
            and key.strip() == key
            and key
            and key not in completions
            and type(status) is int
            and 100 <= status <= 599
        )
        completions[key] = (stamp, line, obj)
    return completions


def _summary(events):
    codes = Counter(dict.fromkeys(_CODES, 0))
    exact = Counter()
    routes = Counter()
    alerts = debug = 0
    for _, line, obj in events.values():
        codes[_CODES[obj["http.resp.status"] // 100 - 1]] += 1
        exact[obj["http.resp.status"]] += 1
        routes[_route(obj)] += 1
        alerts += log_severity._group(line) == "alert"
        debug += obj.get("severity", obj.get("level", "")).lower() == "debug"
    return {
        "complete": len(events),
        "status": codes,
        "http_codes": [{"code": k, "count": exact[k]} for k in sorted(exact)],
        "routes": routes,
        "alerts": alerts,
        "debug": debug,
    }


def _compare(target, pages, calls, replies):
    def call(row):
        return calls[row["call"] - 1]

    p, bounds, lines = _read(target, call(target), replies)
    visible = _events(p, bounds, lines, Counter())
    _require(
        visible and len(visible) == len(lines) and all(_matches(p, s) for s in lines)
    )
    first = min(t for t, _, _ in visible.values())
    earlier = {}
    stats = Counter(
        pages=0,
        unclassified=0,
        alerts=0,
        alerts_before_target=0,
        alerts_in_target=0,
        earlier_occurrences=0,
        repeated_visible=0,
    )
    for peer in pages:
        if "losses" not in peer or not peer["shown"] or peer["multiple_containers"]:
            continue
        q = call(peer)["result"]["params"]
        if any(p[k] != q[k] for k in ("namespace", "pod_name")):
            continue
        stats["pages"] += 1
        q, other_bounds, body = _read(peer, call(peer), replies)
        events = _events(q, other_bounds, body, stats, target_window=bounds)
        for key, event in events.items():
            stamp, line, _ = event
            if key in visible:
                _require(visible[key] == event)
                stats["repeated_visible"] += 1
            if bounds[0] <= stamp < first and _matches(p, line):
                _require(earlier.setdefault(key, event) == event)
                stats["earlier_occurrences"] += 1
    return {
        "issued": target["issued"],
        "returned": target["returned"],
        "archive": target["call"],
        "clipping": target["clipping"],
        "visible": _summary(visible),
        "other_pages": stats,
        "independent_earlier": _summary(earlier),
    }


def _trace(messages, calls):
    pages = handoff._trace(messages, calls)
    _, replies = holmes_io.completed_tools(messages)
    return len(pages), [
        _compare(row, pages, calls, replies) for row in pages if "clipping" in row
    ]


_PUBLIC = (
    frozenset(_CODES)
    | set(_ROUTES.values())
    | {"traces", "logs", "clipped", "cases", "group", "trace"}
    | {"issued", "returned", "archive", "clipping", "visible", "other_pages"}
    | {
        "independent_earlier",
        "selected",
        "available",
        "omitted",
        "delivered",
        "difference",
    }
    | {
        "complete",
        "status",
        "http_codes",
        "code",
        "count",
        "routes",
        "product",
        "other",
    }
    | {
        "alerts",
        "debug",
        "pages",
        "unclassified",
        "alerts_before_target",
        "alerts_in_target",
    }
    | {"earlier_occurrences", "repeated_visible"}
)


def _check_output(value):
    """No arbitrary field names, string values, clock readings or partial output."""
    if isinstance(value, dict):
        _require(value.keys() <= _PUBLIC)
        for item in value.values():
            _check_output(item)
    elif isinstance(value, list):
        for item in value:
            _check_output(item)
    else:
        _require(type(value) is int and 0 <= value < 10**6)


def run():
    groups = (
        (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        audit.archive._records(),
    )
    traces = logs = 0
    cases = []
    for group, records in enumerate(groups, 1):
        for n, (messages, calls) in enumerate(records, 1):
            count, rows = _trace(messages, calls)
            traces += 1
            logs += count
            cases.extend({"group": group, "trace": n, **row} for row in rows)
    _require(traces == 63 and logs == 1387 and len(cases) == 2)
    report = {"traces": traces, "logs": logs, "clipped": len(cases), "cases": cases}
    _check_output(report)
    return report


if __name__ == "__main__":
    try:
        _require(len(sys.argv) == 1)
        print(json.dumps(run(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never expose source paths, IDs or parser input
        sys.exit("Could not verify the visible receipt counts.")
