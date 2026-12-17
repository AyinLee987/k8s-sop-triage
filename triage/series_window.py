"""Compare an unzoned minute range to a uniquely aligned checkout request.

Treat the heading as UTC for this check only. Derive the day from the
verified absolute query, never from the workstation or the current date.
Do not infer a payment entry from a checkout success.
"""

from __future__ import annotations

import re
from collections import Counter

from triage import clock_evidence, log_pages, reported_series
from triage.log_time import NS, timestamp_ns

_DAY = 86400 * NS
_MINUTE = 60 * NS
_CLOCK = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]"
_RANGE = re.compile(rf"^在?({_CLOCK}){reported_series._DASH}({_CLOCK})(?![0-9:])")
_KINDS = ("place_order", "paid", "charge", "quote_end", "converted")


def _minute(text):
    hour, minute = map(int, text.split(":"))
    return (hour * 60 + minute) * _MINUTE


def _period(report, basis):
    # Called only for the address of an already validated list.
    row = report
    for part in basis.split("."):
        row = row[int(part)] if part.isdigit() else row[part]
    match = _RANGE.match(reported_series._compact(row))
    if match:
        return _minute(match[1]), _minute(match[2])
    return None


def _interpret(period, start, end):
    if not period or start is None or end is None or start % _DAY != period[0]:
        return None
    span = (period[1] - period[0]) % _DAY
    if 0 < end - start == span:
        return "until"
    if end - start == span + _MINUTE and end - start < _DAY:
        return "through"


def _window(args, footer):
    bounds = log_pages._time_bounds(args, footer, True)
    if bounds and None not in bounds[:2]:
        return bounds[:2]


def _locate(period, pages, params):
    windows = {}
    for event, _, footer, counts, _ in pages:
        if event["service"] != "checkoutservice":
            continue
        args = params[event["call"]]
        interval = _window(args, footer)
        if not interval or interval != (
            timestamp_ns(args.get("start_time")),
            timestamp_ns(args.get("end_time")),
        ):
            continue
        mode = _interpret(period, *interval)
        if mode:
            windows.setdefault((*interval, mode), []).append(
                {
                    "call": event["call"],
                    "visible_from": event["visible_from"],
                    "shown": counts[1],
                    "omitted": counts[3],
                    "filtered": bool(args.get("filter") or args.get("exclude_filter")),
                }
            )
    if len(windows) == 1:
        return next(iter(windows.items()))


def _position(window, start, end):
    if window is None:
        return {"relation": "unknown"}
    a, b = window
    # Retain an exact boundary contact as a separate case. Some tools
    # include the high endpoint and others do not.
    if b < start:
        return {"relation": "before", "gap_ns": start - b}
    if a > end:
        return {"relation": "after", "gap_ns": a - end}
    if b == start or a == end:
        return {"relation": "boundary"}
    return {"relation": "covers" if a <= start and b >= end else "partial"}


def _inspect(record, events, params, report, basis, rows):
    """Use only inputs from the same validated coverage inspection."""
    period = _period(report, basis)
    if not period:
        return None
    pages = list(clock_evidence._pages(record, events, params))
    located = _locate(period, pages, params)
    if not located:
        return None
    (start, end, mode), anchors = located
    eligible = {
        e["call"]
        for e in events
        if e["tool"] == "fetch_pod_logs" and e.get("service") == "paymentservice" and e.get("boutique")
    }
    comparisons = []
    for event, _, footer, counts, _ in pages:
        number = event["call"]
        if number not in eligible:
            continue
        args = params[number]
        comparisons.append(
            {
                "call": number,
                "visible_from": event["visible_from"],
                "shown": counts[1],
                "omitted": counts[3],
                "filtered": bool(args.get("filter") or args.get("exclude_filter")),
                **_position(_window(args, footer), start, end),
            }
        )
    counts = Counter(r["kind"] for t, r in rows if start <= t < end)
    last = max((t for t, r in rows if r["kind"] == "charge" and t < start), default=None)
    return {
        "assumption": "utc",
        "end_minute": mode,
        "span_seconds": (end - start) // NS,
        "anchors": sorted(anchors, key=lambda a: a["call"]),
        "payments": sorted(comparisons, key=lambda a: a["call"]),
        "unverified_calls": sorted(eligible - {p["call"] for p in comparisons}),
        "within": {k: counts[k] for k in _KINDS},
        "at_end": sum(t == end and r["kind"] == "charge" for t, r in rows),
        "last_earlier_entry_ns": None if last is None else start - last,
    }
