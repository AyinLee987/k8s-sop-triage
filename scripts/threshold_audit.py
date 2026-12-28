"""Compare one published slow-count table with the preceding visible receipts.

python -B -I -S scripts/threshold_audit.py
Matching a count or timestamp cannot prove shared sample membership.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_review as archive
from triage import (
    cart_claim,
    count_review,
    decision_route_counts,
    dispatch_review,
    log_time,
    monitor_log_scope,
    query_review,
    request_sample,
    tool_coach,
)

_require = dispatch_review._require


def counts(durations):
    _require(all(type(t) is int and t >= 0 for t in durations))
    return [
        len(durations),
        sum(t >= 100 for t in durations),
        sum(t >= 180 for t in durations),
        sum(t > 180 for t in durations),
    ]


def _summary(text):
    report = cart_claim._report({"role": "assistant", "content": text})
    claims = list(count_review._tables(report))
    _require(
        len(claims) == 6
        and all(c["field"] == "root_causes.0.evidence.0" for c in claims)
    )
    n = sum(c["n"] for c in claims)
    slow = sum(c["slow"] for c in claims)
    lines = text.strip().splitlines()
    _require("≥100ms" in lines[15])
    for claim, line in zip(claims, lines[17:23], strict=True):
        _, path, total, detail, *_ = line.split("|")
        _require(claim["route"] in path and total.strip() == str(claim["n"]))
        _require(
            detail.strip().startswith(
                "**" + str(claim["slow"]) + ("（" if claim["slow"] else "**")
            )
        )
    pct = f"{100 * slow / n:.1f}%"
    _require(f"合计 {n} 个请求里 {slow} 个慢（{pct}）" in lines[24])
    _require(
        f"全部 >180ms 的尾部延迟：{n} 个请求中 {slow} 个({pct})慢"
        in report["root_causes"][0]["explains"]
    )
    return claims, n, slow


def _footer_pairs(prefix, claims):
    pairs = dict(decision_route_counts._pairs(prefix))
    stages = {}
    for claim in claims:
        pair = pairs[claim["route"], claim["window_ns"]]
        _require(count_review._matches(pair, claim))
        a, b = pair["base"], pair["three"]
        stages[claim["route"]] = [
            a["issued"],
            b["issued"],
            "before" if claim["n"] == a["matched"] else "after",
        ]
    return stages


def _visible(arrivals):
    records = []
    for pos, _, row in monitor_log_scope._distinct(arrivals):
        item = request_sample.completion(row)
        if not request_sample.category(item):
            continue
        route = (
            item.method
            + " "
            + ("/product" if item.path.startswith("/product/") else item.path)
        )
        _require(type(row["http.resp.took_ms"]) is int)
        records.append((pos["issued"], route, item.end, row["http.resp.took_ms"]))
    return records


def audit():
    ((key, messages),) = archive._inputs(Namespace(run="FL07-r2", stdin=False))
    _require(key == "FL07-r2" and sum(m["role"] == "assistant" for m in messages) == 29)
    prefix = messages[:-1]
    text = messages[-1]["content"]
    stats = monitor_log_scope._summary(prefix)
    _require((stats["seconds"], stats["requests"], stats["slow"]) == (166, 479, 60))
    claims, n, slow = _summary(text)
    stages = _footer_pairs(prefix, claims)
    arrivals = tool_coach._arrivals(prefix, latest_only=False)
    rows = _visible(arrivals)
    separate = {
        p["issued"]: counts([x[3] for x in _visible([(p, q, r)])])
        for p, q, r in arrivals
        if q["function"]["name"] == "fetch_pod_logs"
    }
    ids = {i for i, values in separate.items() if values[0]} | {
        i for i, _, _, _ in rows
    }
    paired = {j for x, y, _ in stages.values() for j in (x, y)}
    args = {
        pos["issued"]: query_review._object(req["function"]["arguments"])
        for pos, req, _ in arrivals
        if pos["issued"] in paired | ids
    }
    _require(len({(v["namespace"], v["pod_name"]) for v in args.values()}) == 1)
    header = text.strip().splitlines()[13]
    _require(args[13]["pod_name"] in header)
    (window,) = {(args[i]["start_time"], args[i]["end_time"]) for i in paired}
    start, end = map(log_time.timestamp_ns, window)
    _require(
        end - start == 720 * log_time.NS
        and window[0][11:16] + "–" + window[1][11:16] in header
    )
    _require(all(start <= t <= end for _, _, t, _ in rows))
    _require(
        log_time.timestamp_ns(args[13]["start_time"]) == start
        and log_time.timestamp_ns(args[13]["end_time"]) == end - 60 * log_time.NS
    )
    between = Counter((i, route) for i, route, _, ms in rows if 100 <= ms <= 180)
    _require(all(route in stages for _, route in between))
    return {
        "table": [n, slow],
        "pairs": stages,
        "separate_pages": {i: separate[i] for i in sorted(paired | ids)},
        "deduplicated": counts([ms for *_, ms in rows]),
        "middle": [[i, route, count] for (i, route), count in sorted(between.items())],
    }


if __name__ == "__main__":
    try:
        print(json.dumps(audit(), allow_nan=False))
    except (OSError, *dispatch_review._INVALID):
        sys.exit("Unable to verify the threshold comparison.")
