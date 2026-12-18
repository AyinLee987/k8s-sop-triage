"""Replay one log reply at a time against the initial visible monitor summary.

Run with python -B -I -S tests/monitor_population_pages.py. A batch is available
only after all its replies. Zero first positions mean no observation. The first
merged warning fixes the source pages for detailed comparison, independently
of later replies. A page's independent visible count includes records repeated
on other pages. Its contribution is the count after merging and deduplication.

Widths use the summary's stated duration, never an inferred monitoring start.
requested_exceeds compares requested endpoints, window_exceeds caps a future
end at execution, and span_exceeds compares visible completion timestamps.
The timing comparison considers all eligible pages. The page totals in counts
refer to the first merged warnings, except eligible_pages across the full run.
Application timestamps and the container clock need not agree. A wider query,
or the same Pod name, cannot establish the actual monitoring population.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_population_replay as replay

from triage import (
    cart_request_review,
    holmes_io,
    log_pages,
    log_preview,
    log_retry,
    log_time,
    monitor_log_scope,
    monitor_population,
    request_sample,
    tool_coach,
)

_require = replay._require
_SIGNALS = (
    "unaccounted_min",
    "count_min",
    "rank_min",
    "five_xx",
    "requested_exceeds",
    "window_exceeds",
    "span_exceeds",
)


def _times(arrivals):
    for _, _, row in monitor_log_scope._distinct(arrivals):
        item = request_sample.completion(row)
        if request_sample.category(item):
            yield item.end


def _single(user, duration, pos, request, reply):
    """Remove every other tool call, including siblings. Keep this exact reply."""
    if request["function"]["name"] != log_retry.TOOL:
        return None
    isolated = [user, {"role": "assistant", "tool_calls": [request]}, reply]
    view = monitor_population.inspect(isolated)
    _require(view["through_turn"] == 1)
    if view["state"] == "unavailable":
        return None
    _require(view["state"] in ("check_scope", "no_verified_excess"))
    if view["state"] == "check_scope":
        replay._check(view, 1, [1], population=True)
    params, whole, _, counts = cart_request_review._page(
        request, reply, fill_log_default=True
    )
    _, footer = log_preview.split_output(whole)
    window = log_pages._time_bounds(params, footer, require_closed=False)
    closed = log_pages._time_bounds(params, footer, require_closed=True)
    _require(
        window
        and None not in window[:2]
        and log_pages._source(footer, params)
        and "- Log source: Current and previous container logs" in footer.splitlines()
    )
    start, end = window[:2]
    stamps = list(_times(tool_coach._arrivals(isolated)))
    _require(
        len(stamps) == view["visible"] and start <= min(stamps) <= max(stamps) <= end
    )
    declared = end - start
    if not closed:
        # A future absolute end is clipped to the execution time. Preserve
        # the distinction between requested width and executed width.
        low, high = (
            log_time.timestamp_ns(params[k]) for k in ("start_time", "end_time")
        )
        _require(low == start and high and high > end)
        declared = high - low
    target = params["namespace"], params["pod_name"]
    return target, {
        "issued": pos["issued"],
        "turn": pos["turn"],
        "visible": view["visible"],
        "unaccounted_min": view.get("unaccounted_min", 0),
        "count_min": view.get("count_min", 0),
        "rank_min": view.get("rank_min", 0),
        "five_xx": int(bool(monitor_log_scope.review(isolated))),
        "closed": int(bool(closed)),
        "requested_exceeds": int(declared > duration),
        "window_exceeds": int(end - start > duration),
        "span_exceeds": int(max(stamps) - min(stamps) > duration),
        "filtered": int(bool(params["filter"] or params["exclude_filter"])),
        "shown": counts["shown"],
        "available": counts["available"],
        "omitted": counts["available"] - counts["shown"],
    }


def _first_sources(prefix, note, pages, duration):
    """Compare only pages that actually contributed at this completed prefix."""
    rows, targets = [], set()
    for ref in sorted(note["sources"], key=lambda r: (r["turn"], r["issued"])):
        target, page = pages[ref["issued"]]
        _require(page["turn"] == ref["turn"] and page["visible"] >= ref["distinct"])
        targets.add(target)
        rows.append({**page, "contribution": ref["distinct"]})
    stamps = list(_times(tool_coach._arrivals(prefix, latest_only=False)))
    _require(len(stamps) == note["visible"] == sum(p["contribution"] for p in rows))
    return {
        "through_turn": note["through_turn"],
        "monitor_requests": note["monitor_requests"],
        "visible": note["visible"],
        "unaccounted_min": note["unaccounted_min"],
        "count_min": note["count_min"],
        "rank_min": note["rank_min"],
        "span_exceeds": int(max(stamps) - min(stamps) > duration),
        "distinct_names": len(targets),
        "pages": rows,
    }


def _trace(history):
    wire = []
    _, combined = replay._timeline(iter(history), capture=wire)
    pages, first, detail = {}, dict.fromkeys(_SIGNALS, 0), None
    for turn, (line, note) in enumerate(zip(wire, combined, strict=True), 1):
        prefix = holmes_io.parse_json(line)
        (user,) = [m for m in prefix if m["role"] == "user"]
        duration = monitor_log_scope._summary([user])["seconds"] * log_time.NS
        _require(duration > 0)
        for pos, request, reply in tool_coach._arrivals(prefix):
            _require(pos["turn"] == turn and pos["issued"] not in pages)
            pair = _single(user, duration, pos, request, reply)
            if pair is None:
                continue
            pages[pos["issued"]] = pair
            for key in _SIGNALS:
                if pair[1][key] and not first[key]:
                    first[key] = turn
        if note and detail is None:
            _require(note["through_turn"] == turn)
            detail = _first_sources(prefix, note, pages, duration)
    return {
        "batches": len(wire),
        "eligible_pages": len(pages),
        "first_single": first,
        "first_merged": detail,
    }


def _summary(records):
    counts = Counter(
        traces=len(records),
        batches=sum(r["batches"] for r in records),
        eligible_pages=sum(r["eligible_pages"] for r in records),
    )
    comparisons = {
        k: Counter(before=0, same=0, later=0, never=0, without_merged=0)
        for k in _SIGNALS
    }
    for record in records:
        merged = record["first_merged"]
        for key, first in record["first_single"].items():
            totals = comparisons[key]
            if not merged:
                totals["without_merged"] += int(bool(first))
            elif not first:
                totals["never"] += 1
            else:
                turn = merged["through_turn"]
                totals[
                    "before" if first < turn else "later" if first > turn else "same"
                ] += 1
        if not merged:
            continue
        pages = merged["pages"]
        counts.update(
            merged=1,
            merged_visible=merged["visible"],
            merged_min=merged["unaccounted_min"],
            one_name=int(merged["distinct_names"] == 1),
            merged_span_exceeds=merged["span_exceeds"],
            source_pages=len(pages),
            single_sufficient=int(any(p["unaccounted_min"] for p in pages)),
            any_window_exceeds=int(any(p["window_exceeds"] for p in pages)),
            independent_page_occurrences=sum(p["visible"] for p in pages),
            with_omissions=sum(p["omitted"] > 0 for p in pages),
            standalone_conflicts=sum(p["unaccounted_min"] > 0 for p in pages),
        )
        for key in (
            "requested_exceeds",
            "window_exceeds",
            "span_exceeds",
            "closed",
            "filtered",
        ):
            counts[key] += sum(p[key] for p in pages)
    return counts, comparisons


def run():
    records = [
        {"trace": n, **_trace(history)}
        for n, history in enumerate(replay._histories(), 1)
    ]
    counts, timing = _summary(records)
    _require(
        counts["traces"] == 24 and counts["batches"] == 451 and counts["merged"] == 11
    )
    return {"counts": counts, "timing": timing, "records": records}


if __name__ == "__main__":
    try:
        _require(len(sys.argv) == 1)
        print(json.dumps(run(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never expose transcript details or source paths
        sys.exit("Could not verify the completed page comparisons.")
