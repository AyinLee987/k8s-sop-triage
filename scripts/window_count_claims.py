"""Review stated log counts against steps in the original learning replies.

Bounds refer to the fixed captured input, not the universe of production
events. A matching number is a lead for review, never an attribution.
"""

import csv
import re
import sys

from scripts import request_lookup_demand as demand
from triage import log_pages, log_preview
from triage.log_time import NS

DIGITS = dict(
    zip("一二两三四五六七八九十", (1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10), strict=True)
)
NUMBER = re.compile(
    r"(?<![\d.,零一二两三四五六七八九十百千万])(?P<n>\d{1,3}(?:,\d{3})+|\d+|[一二两三四五六七八九十])"
    r"[\s来多余\x60*~+]{0,8}(?:条|行|logs?\b|lines?\b)",
    re.IGNORECASE,
)
HEAD = (
    "case",
    "call",
    "sent",
    "visible",
    "service",
    "lookback_s",
    "multiple",
    "include",
    "exclude",
    "total",
    "matched",
    "excluded",
    "time_removed",
    "available",
    "shown",
    "max_in_window",
    "mentions_total",
    "mentions_matched",
)
# Author turn, report line, service, lookback in minutes, declaration and
# selected reference pages. Other page and claim types are reviewed separately.
READINGS = (
    ("FL04-r1", 13, 9, "productcatalogservice", 4, 5, "total", 9),
    ("FL04-r2", 19, 54, "productcatalogservice", 5, 5, "total", 13),
    ("FL04-r2", 19, 114, "redis-cart", 10, 90, "total", 35),
    ("FL09-r1", 18, 8, "frontend", 10, 7046, "total", 20),
    ("FL10-r3", 27, 37, "productcatalogservice", 15, 5, "total", 28),
    ("FL04-r3", 18, 31, "frontend", 15, 3, "matched", 29),
    ("FL07-r1", 22, 15, "frontend", 10, 8270, "approx", 29),
    ("FL07-r1", 22, 15, "frontend", 10, 8270, "approx", 30),
)


def numbers(text):
    return {
        DIGITS.get(m["n"]) or int(m["n"].replace(",", ""))
        for m in NUMBER.finditer(text)
    }


def range_counts(page):
    demand.counts(page)
    available = page.get("available", 0)
    removed = page["matched"] - page["excluded"] - available
    return removed, available, page["total"] - removed


def receipts(case, history, archive):
    src = demand.source
    written = {int(k): s for k, s in src.prose(history).items()}
    states = iter(src.receipts(history, archive))
    calls = [
        c
        for m in history
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or []
    ]
    replies = {m["tool_call_id"]: m for m in history if m["role"] == "tool"}
    for i, c in enumerate(calls, 1):
        if c["function"]["name"] != src.LOG:
            continue
        turn, visible, code = next(states)
        if code == "failed":
            continue
        if code != "equal":
            raise ValueError("ambiguous source")
        reply = replies[c["id"]]
        parsed = demand.read(c, reply)
        if not parsed:
            raise ValueError("unlinked page")
        params, page, _ = parsed
        service = params["pod_name"].rsplit("-", 2)[0]
        span = None
        if not params["end_time"] and re.fullmatch(
            r"-[1-9]\d*", params["start_time"] or ""
        ):
            _, footer = log_preview.split_output(reply["content"].replace("\r\n", "\n"))
            bounds = log_pages._time_bounds(params, footer, require_closed=True)
            span = -int(params["start_time"])
            if not bounds or bounds[1] - bounds[0] != span * NS:
                raise ValueError("lookback mismatch")
        removed, available, high = range_counts(page)
        mentions = set().union(
            *(numbers(z) for k, z in written.items() if k >= visible)
        )
        total, matched = page["total"], page["matched"]
        yield (
            case,
            i,
            turn,
            visible,
            service,
            span,
            int(page["multiple_containers"]),
            int(bool(params["filter"])),
            int(bool(params["exclude_filter"])),
            total,
            matched,
            page["excluded"],
            removed,
            available,
            page.get("shown", 0),
            high,
            int(total > 0 and total in mentions),
            int(matched > 0 and matched in mentions),
        )


def verify(cohort, rows):
    papers = {case: demand.source.prose(h) for case, h, _ in cohort}
    index = {(r[0], r[1]): dict(zip(HEAD, r, strict=True)) for r in rows}
    if len(rows) != 532 or len(index) != len(rows):
        raise ValueError("changed cohort")
    for case, turn, line, service, minutes, value, kind, call in READINGS:
        text = papers[case][str(turn)].splitlines()[line - 1]
        if value not in numbers(text) or not re.search(rf"{minutes}\s*分钟", text):
            raise ValueError("changed passage")
        item = index[case, call]
        if (
            item["service"] != service
            or item["visible"] > turn
            or item["lookback_s"] != minutes * 60
        ):
            raise ValueError("changed scope")
        field = "matched" if kind == "matched" else "total"
        bound = item["available"] if field == "matched" else item["max_in_window"]
        if item[field] != value or bound >= value or item["multiple"]:
            raise ValueError("changed evidence")
        alternatives = [
            r
            for r in index.values()
            if r["case"] == case
            and r["service"] == service
            and r["lookback_s"] == minutes * 60
            and r["visible"] <= turn
        ]
        if kind == "total" and any(r["max_in_window"] >= value for r in alternatives):
            raise ValueError("review alternative views")


def emit():
    cohort = sorted(demand.source.ordered())
    rows = [row for item in cohort for row in receipts(*item)]
    verify(cohort, rows)
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(HEAD)
    w.writerows(rows)


if __name__ == "__main__":
    emit()
