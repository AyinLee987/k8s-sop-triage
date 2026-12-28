"""Same-poll comparison of the original route capture and the single-line exception."""

from __future__ import annotations

import time
from collections import defaultdict
from io import StringIO

from scripts import frontend_reread as stream
from scripts.route_gate_review import measure
from triage import remediate
from triage import route_snapshot as table
from triage.holmes_io import parse_object


def group(row):
    key = f"{row.method} {row.path}"
    if row.method == "GET" and row.path.startswith("/product/"):
        code = row.path[9:]
        if (
            len(code) == 10
            and code.isascii()
            and code.isalnum()
            and code.upper() == code
        ):
            return "GET /product/*"
    return (
        key
        if key
        in (
            "GET /",
            "GET /cart",
            "POST /cart",
            "POST /cart/checkout",
            "POST /setCurrency",
        )
        else "other"
    )


def independent(records):
    grouped = defaultdict(list)
    for r in records:
        grouped[group(r)].append(r)
    result = {}
    for label in table.ROUTES:
        chosen = grouped[label]
        ms = [r.took_ms for r in chosen]
        result[label] = {
            "n": len(chosen),
            "min_ms": min(ms, default=None),
            "max_ms": max(ms, default=None),
            "eq100": ms.count(100),
            "gt100": sum(t > 100 for t in ms),
            "ge180": sum(t >= 180 for t in ms),
            "ge1000": sum(t >= 1000 for t in ms),
            **{
                f"s{k}": sum(k * 100 <= r.status < (k + 1) * 100 for r in chosen)
                for k in range(2, 6)
            },
            "ge180_5xx": sum(r.status >= 500 and r.took_ms >= 180 for r in chosen),
        }
    return result


def inspect(body, end, baseline):
    stats, records, _ = measure(body, end)
    notices = unknown = 0
    first_unknown = None
    reserved = []
    for i, line in enumerate(StringIO(body), 1):
        if line.removesuffix("\r\n").removesuffix(
            "\n"
        ) == "env platform is either empty or invalid" and line.endswith("\n"):
            notices += 1
            reserved.append("\n")
            continue
        reserved.append(line)
        if line.strip():
            try:
                parse_object(line)
            except (ValueError, RecursionError, OverflowError, TypeError):
                unknown += 1
                if first_unknown is None:
                    first_unknown = i
    reference = "".join(reserved)
    old = baseline(stats, records, body)
    new = table.capture(stats, records, body)
    expected = baseline(stats, records, reference)
    # Keep the clock value from the single observation. Compare the two parsers'
    # ordered records and all exclusion, refusal, conflict and duplicate totals.
    same = remediate._window(body) == remediate._window(reference)
    newstats, check, _ = measure(reference, end)
    same = (
        same and check == records and {**newstats, "seconds": stats["seconds"]} == stats
    )
    stream.need(same and new == expected, "reference")
    slow = sum(r.took_ms >= 180 and r.status < 500 for r in records)
    if new is not None:
        rows = new["routes"]
        stream.need(
            independent(records) == rows
            and sum(r["ge180"] - r["ge180_5xx"] for r in rows.values()) == slow,
            "aggregation",
        )
    return {
        "notices": notices,
        "other_nonobjects": unknown,
        "first_unknown": first_unknown,
        "requests": len(records),
        "duplicates": stats["duplicate_requests"],
        "health": stats["excluded_health_lines"],
        "errors": stats["http_500"],
        "slow_not_5xx": slow,
        "old": old is not None,
        "blank": expected is not None,
        "new": new is not None,
        "agreement": same and new is not None,
    }


def trial(run, baseline):
    observations = []
    started = time.monotonic()
    for i in range(3):
        time.sleep(max(0, started + 40 * i - time.monotonic()))
        pods = stream.snapshot(run)
        end = int(time.time()) - 3
        data, _ = stream.fetch(run, pods, end, table.MAX_BYTES)
        stream.need(pods == stream.snapshot(run), "changed")
        report = inspect(stream.window(data, end), end, baseline)
        observations.append(report)
        if report["notices"] and report["agreement"]:
            break
    return observations
