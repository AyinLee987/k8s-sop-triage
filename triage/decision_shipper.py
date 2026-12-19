"""Compare an explicit log-shipper warning count with one verified, visible page.

Only flag a count to recheck. No CPU, latency, per-order or incident inference.
Never combine batches from independent pages to exceed the reported count.
"""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    holmes_io,
    log_funnel,
    log_pages,
    log_preview,
    log_retry_bounds,
    log_stages,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)
from triage.log_time import NS, timestamp_ns

_TOOL = "fetch_pod_logs"
_WARNING = "collector busy, batch kept for the next flush"
_MESSAGE = ("batch flushed", _WARNING)
_BASE = {"timestamp", "logger", "severity", "message", "records", "batch", "took_ms"}
_LABEL = re.compile(
    r"boutique/Deployment/([a-z0-9-]+) 新增的 log-shipper sidecar(?:（rev [0-9]+，[0-9:]+）)?"
)
_COUNT = re.compile(
    r"(?:^|[（；])日志显示 (?:took_ms [0-9]+[–-][0-9]+ms、)?([0-9]{1,6}) 次 collector busy"
    r"(?:，占(?:不到)? ?[0-9]+(?:\.[0-9]+)?% 核)?(?=。?$|）)"
)
_QUALIFIED = re.compile(
    r"仅|其中|新增|另外|额外|撤回|引用|假设|更正|并非|不是|上次|可能|误写|示例|[?？]"
    r"|统计|范围|[0-9][:：][0-9]|批次|batch|时间|时段|期间|分钟|小时|窗口|计入|不含|排除|增量|累计|此前|之后|以来|截至|之前",
    re.IGNORECASE,
)


def _claim(item):
    name = _LABEL.fullmatch(item.get("object", ""))
    reason = item.get("why")
    if not name or not isinstance(reason, str) or reason.lower().count("collector busy") != 1:
        return None
    if _QUALIFIED.search(reason):
        return None
    match = _COUNT.search(reason)
    return (name[1], int(match[1])) if match else None


def _batch(line, window):
    try:
        row = holmes_io.parse_object(line)
    except (ValueError, RecursionError):
        return None
    if row.get("logger") != "log-shipper" or row.get("message") not in _MESSAGE:
        return None
    busy = row["message"] == _WARNING
    if (
        row.keys() != (_BASE if busy else _BASE | {"bytes"})
        or row["severity"] != ("warning" if busy else "info")
        or any(type(row[k]) is not int for k in ("batch", "records", "took_ms"))
        or not 140 <= row["records"] <= 420
        or row["batch"] <= 0
        or row["took_ms"] < 0
    ):
        return None
    if not busy:
        size = row["bytes"]
        if type(size) is not int or size % row["records"] or not 180 <= size // row["records"] <= 260:
            return None
    stamp = timestamp_ns(row["timestamp"])
    if (
        stamp is None
        or not row["timestamp"].endswith("Z")
        or stamp % NS
        or not window[0] <= stamp <= window[1]
    ):
        return None
    return row["batch"], stamp, busy


def _page(request, reply, args):
    if (
        reply.get("name") != _TOOL
        or reply.get("status", "success") != "success"
        or not tool_retry_context._plain(request, reply)
    ):
        return None
    window = tuple(timestamp_ns(args[k]) for k in ("start_time", "end_time"))
    if None in window:
        return None
    state, text = turn_replay.visible_body(args, reply, _TOOL)
    if state != "verified":
        return None
    # _evidence has validated the request scope. Retain intermediate counts
    # for comparing displays even when the returned rows match.
    counts = log_funnel._formatted_totals(args, text, stages=True)
    if not counts or not counts["multiple_containers"]:
        return None
    body, footer = log_preview.split_output(text.replace("\r\n", "\n").lstrip("\n"))
    if not log_pages.times_fit(args, footer, *window):
        return None
    inc, exc = (log_retry_bounds._literals(args[k]) if args[k] else () for k in ("filter", "exclude_filter"))
    if inc is None or exc is None:
        return None
    prefix = args["pod_name"] + "/log-shipper: "
    batches = {}
    previous = None
    for n, line in enumerate(body.splitlines(), 1):
        if not line.startswith(prefix):
            return None
        raw = line[len(prefix) :]
        if (
            not raw.isascii()
            or (inc and not any(k in raw.lower() for k in inc))
            or any(k in raw.lower() for k in exc)
        ):
            return None
        event = _batch(raw, window)
        if not event:
            return None
        batch, stamp, busy = event
        if previous and (previous[0] >= batch or previous[1] >= stamp):
            return None
        previous = (batch, stamp)
        if busy:
            batches[n] = raw
    return counts, batches, body


def _evidence(history, service):
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        if fn["name"] != _TOOL:
            continue
        args = query_review._object(fn["arguments"])
        if log_stages._scope(args) != service or not (observed := _page(req, reply, args)):
            continue
        counts, batches, body = observed
        if batches:
            source = tuple(args[k] for k in ("namespace", "pod_name", "start_time", "end_time"))
            yield (
                source,
                {**pos, "shown": counts["shown"], "available": counts["available"], "lines": list(batches)},
                set(batches.values()),
                (args, counts, body),
            )


def review(history, message):
    """Caller has verified a single uncompressed terminal choice. Never authorize an edit."""
    report = cart_claim._report(message)
    if not report:
        return None
    claims = [(i, c) for i, item in enumerate(report.get("not_causes", [])) if (c := _claim(item))]
    if len(claims) != 1:
        return None
    index, (service, stated) = claims[0]
    pages = list(_evidence(history, service))
    exceeds = [page for page in pages if len(page[1]["lines"]) > stated]
    if not exceeds or len({p[0][1] for p in pages}) != 1:
        return None
    # A repeated display cannot make an independently sufficient page
    # disappear. Never combine pages, infer event identity, or choose among
    # different qualifying queries, row sequences or filtering counts.
    source, ref, lines, display = min(exceeds, key=lambda p: (p[1]["visible_from"], p[1]["issued"]))
    if any(p[3] != display for p in exceeds):
        return None
    overlaps = [
        {k: other[k] for k in ("issued", "turn", "visible_from")} | {"same_rows": len(lines & rows)}
        for key, other, rows, _ in pages
        if key == source and other is not ref and lines & rows
    ]
    overlaps.sort(key=lambda p: (p["visible_from"], p["issued"]))
    return {"field": f"not_causes.{index}.why", "stated": stated, "page": ref, "overlaps": overlaps}
