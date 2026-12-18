"""Audit visible peers of verified exclusions of the literal string null.

Run with python -B -I -S tests/log_null_followups.py. I, R, A are the one-based
issue, reply and archive positions among all tools in one investigation.
Peers may precede the exclusion. Counts deduplicate by archive page and row
position, never by message text. A Pod name need not identify one instance.
Application timestamps only screen for possible overlap with executed windows.
They cannot establish the container clock, a retained input or a lost event.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_handoff_replay as handoff

from triage import (
    holmes_io,
    log_funnel,
    log_pages,
    log_preview,
    log_severity,
    log_stages,
    log_time,
    recommendation_match,
)

audit = handoff.audit


def _require(ok):
    if not ok:
        raise ValueError("unverified comparison")


def _marker(line):
    """Accept only the observed single null field. Reject ambiguous or new shapes."""
    if "null" not in line.lower():
        return None
    _require(len(line) <= log_severity._MAX_LINE and not log_severity._too_deep(line))
    row = holmes_io.parse_object(line)
    level = log_severity._group(line)
    _require(
        row.keys() == {"timestamp", "name", "severity", "message", "taskName"}
        and row["taskName"] is None
        and all(isinstance(row[k], str) and row[k] for k in ("name", "message"))
        and line.lower().count("null") == 1
        and re.search(r'"taskName"\s*:\s*null\s*[,}]', line)
        and level in ("alert", "other")
    )
    # Read the printed decimal seconds directly, before binary float rounding.
    stamp = json.loads(line, parse_float=Decimal)["timestamp"]
    _require(
        type(stamp) in (int, Decimal)
        and 0 < stamp < 2**32
        and Decimal(stamp).as_tuple().exponent >= -9
    )
    return (
        int(stamp * log_time.NS),
        level,
        recommendation_match.identifiers(row) is not None,
    )


def _window(params, footer, multiple):
    """Require the echoed target and clock. Clip a future endpoint at execution."""
    lines = [s for s in footer.splitlines() if s]
    rest = log_funnel._header(params, lines)
    marker = log_funnel._MULTI
    # Empty pages can end in generated suggestions starting with "Pod" and
    # "Container". Only remove a complete, verified formatter postscript.
    if "⚠️  Possible reasons:" in lines:
        _require(log_stages._formatted_empty(params, footer))
        lines = lines[: lines.index("⚠️  Possible reasons:")]
    _require(
        rest
        and type(multiple) is bool
        and params["namespace"] == "boutique"
        and all(lines.count(s) == 1 for s in lines[6:9])
        and lines.count(marker) == int(multiple)
        and (rest[0] == marker) == multiple
        and not any(s.startswith(("- Container:", "- Container Name:")) for s in lines)
        and log_pages._source("\n".join(s for s in lines if s != marker), params)
    )
    bounds = log_pages._time_bounds(params, footer, require_closed=False)
    closed = log_pages._time_bounds(params, footer, require_closed=True)
    _require(bounds and None not in bounds[:2] and bounds[0] < bounds[1])
    return bounds[0], bounds[1], closed is not None


def _page(row, call):
    """The handoff has already checked receipt identity, visibility and counters."""
    result = call["result"]
    params = result["params"]
    body, footer = log_preview.split_output(result["data"])
    _require(
        log_pages.archived_output(call, body, footer, params)
        and not log_preview.clipped(body)
    )
    multi = row["multiple_containers"]
    window = _window(params, footer, multi)
    lines = body.splitlines()
    _require(len(lines) == row["shown"] and (not body or lines == body.split("\n")))
    hits = {}
    for i, line in enumerate(lines):
        if multi:
            prefix, sep, line = line.partition(": ")
            pod, slash, container = prefix.partition("/")
            _require(
                sep
                and slash
                and pod == params["pod_name"]
                and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", container)
                and "null" not in prefix.lower()
            )
        else:
            _require(not re.match(r"^[a-z0-9.-]+/[a-z0-9-]+: ", line))
        _require(line.strip())
        if hit := _marker(line):
            _require(not row["literal_exclude"] and window[0] <= hit[0] <= window[1])
            hits[i] = hit
    return window, hits


def _location(row):
    return {"I": row["issued"], "R": row["returned"], "A": row["call"]}


def _trace(messages, calls):
    rows = handoff._trace(messages, calls)
    verified = [r for r in rows if "losses" in r]
    literal = [r for r in verified if r["literal_exclude"]]
    originals = [r for r in literal if r["losses"]["exclude"]]
    counts = Counter(
        calls=len(rows), verified_exclusions=len(literal), removed=len(originals)
    )
    pages, peers, screened = {}, set(), set()
    cases = []

    def params(row):
        return calls[row["call"] - 1]["result"]["params"]

    def page(row):
        a = row["call"]
        if a not in pages:
            pages[a] = _page(row, calls[a - 1])
        return pages[a]

    for original in originals:
        x = params(original)
        left, _ = page(original)
        pairs = []
        for peer in verified:
            y = params(peer)
            if original is peer or any(x[k] != y[k] for k in ("namespace", "pod_name")):
                continue
            a = peer["call"]
            peers.add(a)
            right, hits = page(peer)
            within = [i for i, (t, _, _) in hits.items() if left[0] <= t <= left[1]]
            screened.update((a, i) for i in within)
            single = not (
                original["multiple_containers"] or peer["multiple_containers"]
            )
            same_window = left[2] and right[2] and left[:2] == right[:2]
            only_exclusion = not y["exclude_filter"] and all(
                x[k] == y[k] for k in x if k != "exclude_filter"
            )
            order = (
                "later"
                if peer["turn"] >= original["visible_from"]
                else "earlier"
                if original["turn"] >= peer["visible_from"]
                else "parallel"
            )
            pairs.append(
                {
                    **_location(peer),
                    "order": order,
                    "single_both": single,
                    "closed": right[2],
                    "same_closed_window": same_window,
                    "only_exclusion_removed": only_exclusion,
                    "no_exclusion": not y["exclude_filter"],
                    "same_include": x["filter"] == y["filter"],
                    "same_limit": x["limit"] == y["limit"],
                    "all_input_shown": peer["shown"] == peer["total"],
                    "total": peer["total"],
                    "shown": peer["shown"],
                    "available": peer["available"],
                    "task_null": len(hits),
                    "recognized_list": sum(is_list for _, _, is_list in hits.values()),
                    "weak_overlap": len(within),
                    "after_original_window": sum(
                        t > left[1] for t, _, _ in hits.values()
                    ),
                }
            )
        counts["pairs"] += len(pairs)
        for field in (
            "same_closed_window",
            "only_exclusion_removed",
            "task_null",
            "weak_overlap",
        ):
            counts["originals_with_" + field] += any(p[field] for p in pairs)
        counts["originals_with_single_overlap"] += any(
            p["single_both"] and p["weak_overlap"] for p in pairs
        )
        counts["originals_with_unexcluded_overlap"] += any(
            p["no_exclusion"] and p["weak_overlap"] for p in pairs
        )
        cases.append(
            {
                **_location(original),
                "closed": left[2],
                "multiple": original["multiple_containers"],
                "total": original["total"],
                "excluded_before_time": original["losses"]["exclude"],
                "shown": original["shown"],
                "peers": pairs,
            }
        )
    markers = [hit for a in peers for hit in pages[a][1].values()]
    counts.update(
        peer_pages=len(peers),
        pages_with_task_null=sum(bool(pages[a][1]) for a in peers),
        task_null_rows=len(markers),
        alert_rows=sum(level == "alert" for _, level, _ in markers),
        other_rows=sum(level == "other" for _, level, _ in markers),
        recognized_list_rows=sum(is_list for _, _, is_list in markers),
        weak_overlap_rows=len(screened),
        weak_overlap_list_rows=sum(pages[a][1][i][2] for a, i in screened),
    )
    return counts, cases


def run():
    groups = {
        "pilot": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "archive": audit.archive._records(),
    }
    counts, cases = Counter(), []
    for group, records in groups.items():
        for n, (messages, calls) in enumerate(records, 1):
            totals, rows = _trace(messages, calls)
            counts.update(totals)
            counts["traces"] += 1
            cases.extend({"group": group, "trace": n, **row} for row in rows)
    _require(counts["traces"] == 63 and counts["calls"] == 1387)
    return {"counts": counts, "cases": cases}


if __name__ == "__main__":
    try:
        _require(len(sys.argv) == 1)
        print(json.dumps(run(), sort_keys=True))
    except (OSError, ArithmeticError, *audit.pilots._INVALID):
        sys.exit("Could not verify the tool-only comparisons.")
