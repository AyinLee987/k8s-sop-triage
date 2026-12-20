"""Re-filter only previously visible, verified frontend rows using a pinned Python Holmes filter."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import log_window_repro as pinned
from scripts import redecision
from triage import (
    cart_request_review,
    cart_write_filter,
    frontend_events,
    holmes_io,
    query_arguments,
    query_review,
    tool_coach,
    tool_evidence,
)
from triage.redecision import require

OPTIONS = {
    "literal": "POST /cart",
    "path": "/cart",
    "ordered": "POST.*/cart",
    "fields": cart_write_filter.COMPLETIONS,
}
LIMITS = (None, 120, 20)


def _target(line):
    """Independent semantic check. Keep non-successful HTTP completions."""
    if not line.lstrip().startswith("{"):
        require("/cart" not in line and "request complete" not in line)
        return None
    row = holmes_io.parse_object(line)
    require(frontend_events.app_source(row))
    if row.get("message") != "request complete":
        return None
    require(all(type(row.get(k)) is str and row[k] for k in ("http.req.method", "http.req.path")))
    if (row["http.req.method"], row["http.req.path"]) != ("POST", "/cart"):
        return None
    key, status, ms = row.get("http.req.id"), row.get("http.resp.status"), row.get("http.resp.took_ms")
    require(type(key) is str and key.strip() and type(status) is int and 100 <= status <= 599)
    require(type(ms) is int and 0 <= ms)
    return key, status


def select(api, lines, method, limit):
    """Only the original order matters. Never execute a saved expression or simulate a new clock."""
    require(method in OPTIONS and limit in LIMITS)
    args = api.FetchPodLogsParams(
        namespace="boutique", pod_name="frontend-replay", filter=OPTIONS[method], limit=limit
    )
    rows = [
        api.StructuredLog(timestamp_ms=i, container="server", content=line) for i, line in enumerate(lines, 1)
    ]
    shown, total, inc, exc, excluded, removed = api.filter_logs(rows, args)
    require(not inc and not exc and removed == 0 and total + excluded == len(lines))
    require(len(shown) == (min(limit, total) if limit else total))
    positions = [row.timestamp_ms - 1 for row in shown]
    require(
        positions == sorted(set(positions))
        and all(row.content == lines[i] for i, row in zip(positions, shown, strict=True))
    )
    return positions


def pages(stats):
    for case, h, archive in redecision.histories():
        stats["runs"] += 1
        saved = {r["tool_call_id"]: r for r in archive}
        for _, req, reply in tool_coach._arrivals(h, latest_only=False):
            if req["function"]["name"] != "fetch_pod_logs":
                continue
            stats["all_logs"] += 1
            page = cart_request_review._page(req, reply, fill_log_default=True)
            if not page:
                continue
            _, body, text, counts = page
            actual = query_review._object(req["function"]["arguments"])
            item = saved[req["id"]]
            require(query_arguments.receipt_consistent(item, req, reply))
            require(not tool_evidence.problem(item, actual, reply, body.strip(), compare_archive=True))
            lines = text.splitlines()
            require(len(lines) == counts["shown"])
            stats["partial"] += int(counts["available"] > len(lines))
            yield case, lines


def compare(api, inputs, stats):
    stats.update({"pages": 0, "rows": 0, "target_pages": 0, "targets": 0})
    identities = {}
    runs = set()
    selected = {(method, limit): Counter() for method in OPTIONS for limit in LIMITS}
    matched = {key: set() for key in selected}
    for case, lines in inputs:
        targets = {}
        stats["pages"] += 1
        stats["rows"] += len(lines)
        for i, line in enumerate(lines):
            if observation := _target(line):
                key, status = observation
                pair = case, key
                require(identities.setdefault(pair, (line, status)) == (line, status))
                targets[i] = pair
        if targets:
            runs.add(case)
            stats["target_pages"] += 1
            stats["targets"] += len(targets)
        for spec, counts in selected.items():
            found = select(api, lines, *spec)
            hits = targets.keys() & set(found)
            matched[spec].update(targets[i] for i in hits)
            counts["shown"] += len(found)
            counts["hits"] += len(hits)
            counts["any"] += int(bool(hits))
            counts["full"] += int(bool(targets) and len(hits) == len(targets))
    stats.update(
        {
            "unique": len(identities),
            "target_runs": len(runs),
            "other_status": sum(v[1] != 302 for v in identities.values()),
        }
    )
    for k, seen in matched.items():
        selected[k]["unique"] = len(seen)
        selected[k]["other_status"] = sum(identities[q][1] != 302 for q in seen)
    return {
        "input": dict(stats),
        "queries": {
            method: {str(limit or "all"): dict(selected[method, limit]) for limit in LIMITS}
            for method in OPTIONS
        },
    }


def controls(api):
    def row(i):
        return {
            "http.req.id": str(i),
            "http.req.path": "/cart",
            "http.req.method": "POST",
            "message": "request complete",
            "http.resp.status": 500 if i % 2 else 302,
            "http.resp.took_ms": 10,
        }

    lines = [
        json.dumps(row(i) if i % 3 else dict(reversed(row(i).items()))).replace(
            "/cart", r"\/cart" if i % 3 == 1 else "/cart"
        )
        for i in range(121)
    ]
    lines.extend(
        json.dumps({**row(150), k: v})
        for k, v in (
            ("message", "request started"),
            ("http.req.path", "/cart/checkout"),
            ("http.req.method", "GET"),
            ("http.req.method", "post"),
        )
    )
    result = compare(api, [(1, lines), (2, [])], Counter())["queries"]["fields"]
    require(
        [(result[k]["unique"], result[k]["other_status"]) for k in ("all", "120", "20")]
        == [(121, 60), (120, 60), (20, 10)]
    )
    nested = json.dumps({"inner": row(1)})
    require(select(api, [nested], "fields", None) == [0] and _target(nested) is None)


def run(source):
    stats = Counter()
    api = pinned._load(source)
    controls(api)
    report = compare(api, pages(stats), stats)
    require((stats["runs"], stats["all_logs"]) == (24, 546))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
