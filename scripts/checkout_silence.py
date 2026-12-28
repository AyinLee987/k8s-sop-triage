"""Audit the visible support for one time-gap claim. No RPC joins or clock corrections."""

import csv
import sys
from collections import Counter

from scripts import request_lookup_demand as demand
from triage import holmes_io, log_pages, log_preview
from triage.log_time import NS, timestamp_ns

MS = NS // 1000
ZERO = timestamp_ns("2026-11-25T11:06:00Z")
LEFT, RIGHT = 215 * MS, 422 * MS
SOURCES = (
    "currencyservice",
    "cartservice",
    "shippingservice",
    "productcatalogservice",
    "checkoutservice",
    "paymentservice",
)
HEAD = (
    "call",
    "sent",
    "visible",
    "service",
    "from_ms",
    "to_ms",
    "covers",
    "multiple",
    "text_filter",
    "total",
    "eligible",
    "shown",
    "unknown",
    "at_left",
    "inside",
    "inside_left_bucket",
    "at_right",
    "before",
    "after",
)


def clock(line, pod, multi):
    if multi:
        mark = pod + "/server: "
        if not line.startswith(mark):
            return None
        line = line[len(mark) :]
    try:
        obj = holmes_io.parse_object(line)
    except (ValueError, RecursionError):
        return None
    if "timestamp" in obj and "time" not in obj:
        return timestamp_ns(obj["timestamp"])
    if (
        "timestamp" not in obj
        and type(obj.get("time")) is int
        and 10**12 <= obj["time"] < 10**13
    ):
        return obj["time"] * MS
    return None


def group(stamps):
    counts = Counter()
    for stamp in stamps:
        if stamp is None:
            counts["unknown"] += 1
            continue
        offset = stamp - ZERO
        if offset == LEFT:
            counts["at_left"] += 1
        elif offset == RIGHT:
            counts["at_right"] += 1
        elif LEFT < offset < RIGHT:
            counts["inside"] += 1
            counts["inside_left_bucket"] += offset < LEFT + MS
        elif offset < LEFT:
            counts["before"] += 1
        else:
            counts["after"] += 1
    return counts


def entry(page, params, body, window, index, turn, visible, service):
    start, end, _ = window
    if start is None or end is None or not start < end or not turn < visible <= 27:
        raise ValueError("unresolved timing")
    if (start - ZERO) % MS or (end - ZERO) % MS:
        raise ValueError("window precision")
    multi = page["multiple_containers"]
    rows = body.splitlines()
    if page.get("shown", 0) != len(rows):
        raise ValueError("incomplete display")
    times = group(clock(row, params["pod_name"], multi) for row in rows)
    return (
        index,
        turn,
        visible,
        service,
        (start - ZERO) // MS,
        (end - ZERO) // MS,
        int(start <= ZERO + LEFT and end >= ZERO + RIGHT),
        int(multi),
        int(bool(params["filter"] or params["exclude_filter"])),
        page["total"],
        page.get("available", 0),
        len(rows),
        *(times[k] for k in HEAD[12:]),
    )


def audit(history, archive):
    src = demand.source
    text = src.prose(history)
    if list(text)[-1] != "27" or not all(
        s in text["27"]
        for s in (
            "没有任何其它下游调用，故延迟不在这些服务",
            ".215 到 .422",
            "15 分钟仅 5 行",
        )
    ):
        raise ValueError("different claim")
    states = iter(src.receipts(history, archive))
    replies = {m["tool_call_id"]: m for m in history if m["role"] == "tool"}
    calls = [
        c
        for m in history
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or []
    ]
    pods = {}
    for i, call in enumerate(calls, 1):
        if call["function"]["name"] != src.LOG:
            continue
        turn, visible, state = next(states)
        if state != "equal":
            raise ValueError("unlinked page")
        reply = replies[call["id"]]
        data = demand.read(call, reply)
        if data is None:
            raise ValueError("unknown stages")
        p, page, body = data
        pod = p["pod_name"]
        service = pod.partition("-")[0]
        if service not in SOURCES:
            continue
        if pods.setdefault(service, pod) != pod:
            raise ValueError("review multiple Pod names")
        _, footer = log_preview.split_output(reply["content"].replace("\r\n", "\n"))
        window = log_pages._time_bounds(p, footer, require_closed=True)
        if not window:
            raise ValueError("window not declared")
        yield entry(page, p, body, window, i, turn, visible, service)
    if set(pods) != set(SOURCES):
        raise ValueError("source missing")


if __name__ == "__main__":
    ((_, h, a),) = [item for item in demand.source.ordered() if item[0] == "FL10-r3"]
    observed = list(audit(h, a))
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(HEAD)
    w.writerows(observed)
