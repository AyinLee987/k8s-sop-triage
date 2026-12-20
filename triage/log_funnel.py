"""Verified line counts from nonempty frontend pages of the pinned Holmes log tool.

These describe one query's text filters, time window and display cap. They
do not count unique requests or certify that the filter expressed its intent.
"""

from __future__ import annotations

import re

from triage.log_pages import (
    _DISPLAY,
    _TOTAL,
    _counts,
    _source,
    _time_bounds,
    archived_output,
    reviewed_events,
    validated_pages,
)
from triage.log_preview import TRUNCATION_PREFIX, split_output
from triage.log_stages import (
    _COUNT,
    _FIELDS,
    _count,
    _scope,
    extended_display_window,
    fixed_lookback,
    followup_service,
)
from triage.log_time import timestamp_ns

_BAR = "=" * 80
_MULTI = "- Container(s): Multiple containers"
_HINTS = [
    "⚠️  Hit display limit! Suggestions:",
    "  - Add exclude_filter to remove noise: exclude_filter='<pattern1>|<pattern2>|<pattern3>'",
    "  - Narrow time range to see fewer logs",
    "  - Use more specific filter: filter='<term1>.*<term2>|<exact-phrase>'",
]


def _header(params, lines, *, followup=False):
    """Require the source, clock and time selection in their original positions."""
    if (
        params.keys() != _FIELDS
        or len(lines) < 13
        or lines[:4] != [_BAR, "LOG QUERY METADATA", _BAR, "Time Context:"]
        or not (stamp := re.fullmatch(r"- Query executed at: ([0-9T:Z-]{20}) \(UTC\)", lines[4]))
        or timestamp_ns(stamp[1]) is None
        or lines[5:9]
        != [
            "Query Parameters:",
            f"- Pod: {params['pod_name']}",
            "- Namespace: boutique",
            "- Log source: Current and previous container logs",
        ]
        or (params["limit"] is not None and type(params["limit"]) is not int)
    ):
        return None
    for key in ("start_time", "end_time", "filter", "exclude_filter"):
        value = params[key]
        if value is not None and (
            type(value) is not str or len(value) > 1024 or value.splitlines() not in ([], [value])
        ):
            return None
    start, end = params["start_time"], params["end_time"]
    if not (start or end):
        if lines[9] != "- Log time range: None (fetching logs available via `kubectl logs`)":
            return None
        return lines[10:]
    span = f"- Log time range: {start or 'beginning'} (UTC) to {end or 'now'} (UTC)"
    if not re.fullmatch(re.escape(span) + r"(?: \([a-z0-9 ,]+\))?", lines[9]):
        return None
    if followup and fixed_lookback(params):
        # An explicit anchor may not be clipped to execution time. Never fall
        # through to display-only rules if the paired clock check fails.
        if not _time_bounds(params, "\n".join(lines), require_closed=True):
            return None
    elif not _time_bounds(params, "\n".join(lines), require_closed=False):
        # The formatter copies the submitted offsets under a fixed UTC label.
        # The exact span above can corroborate a display, never an event clock.
        if not followup or not extended_display_window(params):
            return None
        if not start.startswith("-"):
            executed = timestamp_ns(stamp[1])
            if timestamp_ns(start) >= executed or (end and timestamp_ns(end) > executed):
                return None
    if re.fullmatch(r"  Started: [a-z0-9 ]+(?: \| Ended: [a-z0-9 ]+)?", lines[10]):
        return lines[11:]
    return lines[10:]


def _text_counts(params, footer, counts, *, followup=False):
    total, shown, available, omitted = counts
    if len(footer) > 65536 or not (
        lines := _header(params, [s for s in footer.splitlines() if s], followup=followup)
    ):
        return None
    cursor = iter(lines)
    take = cursor.__next__
    include, exclude = params["filter"], params["exclude_filter"]
    if take() != f"Total logs found before filtering: {total:,}":
        return None
    if (include or exclude) and take() != "Filtering Applied:":
        return None
    matched, excluded = total, 0
    if include:
        if take() != f"  1. Include filter: '{include}'" or include == exclude:
            return None
        line = take()
        matched = _count(rf"     → Matched: ({_COUNT}) logs \([0-9]{{1,3}}\.[0-9]% of total\)", line)
        if not line.endswith(f"({matched / total * 100:.1f}% of total)"):
            return None
    if exclude:
        if take() != f"  2. Exclude filter: '{exclude}'":
            return None
        excluded = _count(rf"     → Excluded: ({_COUNT}) logs", take())
        # The pinned tool prints the count AFTER the time window here.
        if take() != f"     → Remaining: {available:,} logs":
            return None
    if not available <= matched - excluded <= matched <= total:
        return None
    if not (params["start_time"] or params["end_time"]) and matched - excluded != available:
        return None
    if shown != min(available, params["limit"] or available):
        return None
    if omitted:
        display = f"latest {shown:,} of {available:,} filtered logs ({omitted:,} omitted)"
    else:
        display = f"all {shown:,} " + ("filtered " if available != total else "") + "logs"
    if take() != f"Display: Showing {display}":
        return None
    if list(cursor) != (_HINTS + [_BAR] if omitted else [_BAR]):
        return None
    return matched, excluded


def _matched(params, footer, counts):
    result = _text_counts(params, footer, counts)
    return result[0] if result else None


def filtering(params, text):
    """Expose validated filter counts for one nonempty, single-container frontend response."""
    if _scope(params) != "frontend" or not isinstance(text, str):
        return None
    body, footer = split_output(text.replace("\r\n", "\n").lstrip("\n"))
    if not body.strip() or not footer or len(footer) > 65536:
        return None
    try:
        counts = _counts(params, body, footer)
        if not counts or not (stages := _text_counts(params, footer, counts)):
            return None
    except (ValueError, StopIteration):
        return None
    total, shown, available, _ = counts
    matched, excluded = stages
    return {
        "total": total,
        "matched": matched,
        "excluded": excluded,
        "available": available,
        "shown": shown,
    }


def clipped_display(params, text):
    """Keep a marker and a page's advertised counts separate from verified coverage."""
    if not _scope(params) or not isinstance(text, str):
        return None
    body, footer = split_output(text.replace("\r\n", "\n").lstrip("\n"))
    if not footer or len(footer) > 65536 or not body.startswith(TRUNCATION_PREFIX):
        return None
    lines = body.split("\n")
    if (
        lines[0] != TRUNCATION_PREFIX
        or body.count(TRUNCATION_PREFIX) != 1
        or body.splitlines() != lines
        or any(not s.strip() for s in lines)
        or not _source(footer, params)
    ):
        return None
    totals = [m for line in footer.splitlines() if (m := _TOTAL.fullmatch(line))]
    displays = [m for line in footer.splitlines() if (m := _DISPLAY.fullmatch(line))]
    if len(totals) != 1 or len(displays) != 1:
        return None
    display = displays[0]
    total, selected, available, omitted = (
        int(n.replace(",", ""))
        for n in (totals[0][1], display[1] or display[2], display[3] or display[1], display[4] or "0")
    )
    delivered = len(lines) - 1
    # If even a literal log row with the marker would give the advertised
    # count, we cannot independently establish a display discrepancy.
    if selected + omitted != available or not len(lines) < selected <= available <= total:
        return None
    try:
        if not _text_counts(params, footer, (total, selected, available, omitted)):
            return None
    except (ValueError, StopIteration):
        return None
    return {
        "available": available,
        "omitted": omitted,
        "selected": selected,
        "delivered": delivered,
        "difference": selected - delivered,
    }


def visible_totals(params, text, *, followup=False) -> dict | None:
    """Count a linked, nonempty reply. These totals do not establish full time or container coverage."""
    scope = followup_service if followup else _scope
    if not scope(params) or not isinstance(text, str):
        return None
    return _formatted_totals(params, text, followup=followup)


def _formatted_totals(params, text, *, stages=False, followup=False):
    """Parse the seven formatter fields after the caller has selected its supported scope."""
    # The message envelope can leave a newline before the first actual log line.
    body, footer = split_output(text.replace("\r\n", "\n").lstrip("\n"))
    if not body.strip() or not footer or len(footer) > 65536:
        return None
    lines = [line for line in footer.split("\n") if line]
    multi = _MULTI in lines
    if multi:
        # Only a page-wide count may use the aggregate marker. The normal
        # validators still check every surrounding field in its original order.
        index = lines.index(_MULTI)
        if (
            lines.count(_MULTI) != 1
            or index not in (10, 11)
            or not lines[index - 1].startswith(("- Log time range: ", "  Started: "))
            or index + 1 >= len(lines)
            or not lines[index + 1].startswith("Total logs found before filtering: ")
        ):
            return None
        del lines[index]
        footer = "\n".join(lines)
    try:
        counts = _counts(params, body, footer)
        if not counts or not (selection := _text_counts(params, footer, counts, followup=followup)):
            return None
    except (ValueError, StopIteration):
        return None
    total, shown, available, _ = counts
    result = {
        "total": total,
        "shown": shown,
        "available": available,
        "multiple_containers": multi,
    }
    if stages:
        result["matched"], result["excluded"] = selection
    return result


def pages(raw, trace) -> list[dict]:
    """Report counts in call order, using only pages visible in this reviewed trace."""
    if not isinstance(raw, dict) or not isinstance(trace, dict):
        return []
    params = {}
    if not (events := reviewed_events(raw, trace, params)):
        return []
    result = []
    for event, body, footer, counts in validated_pages(raw, events, params, {"frontend"}):
        call = event["call"]
        args = params[call]
        if not archived_output(raw["tool_calls"][call - 1], body, footer, args):
            continue
        try:
            matched = _matched(args, footer, counts)
        except (ValueError, StopIteration):
            continue
        if matched is not None:
            total, shown, available, omitted = counts
            result.append(
                {
                    "call": call,
                    "visible_from": event["visible_from"],
                    "total": total,
                    "matched": matched,
                    "available": available,
                    "shown": shown,
                    "omitted": omitted,
                    "has_exclude": bool(args["exclude_filter"]),
                }
            )
    return sorted(result, key=lambda item: item["call"])
