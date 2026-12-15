"""Replay a pinned loopback burst through the frontend monitor and optional route counts.

Only the disposable services write temporary logs. The two monitor inputs, client
events and per-request data stay in memory. No cluster or model is involved.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from triage import remediate, route_prompt, route_snapshot
from triage.kube import KubeResult

from . import journey, journey_trace, runtime, upstream
from .lab import _write

_SESSION = re.compile(r"b05e0001-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_PRODUCT = ("GET", "/product", 200)
_ADD = ("POST", "/cart", 302)
_VIEW = ("GET", "/cart", 500)
_ORDER = ("POST", "/cart/checkout", 200)
_EXPECTED = {
    "GET /product/*": (4, 200),
    "POST /cart": (4, 302),
    "GET /cart": (9, 500),
    "POST /cart/checkout": (2, 200),
}


def _read(body, extended):
    """Return the same canned poll for either observer. Never call a Kubernetes client."""
    calls = []

    def read(args, timeout):
        calls.append((tuple(args), timeout))
        if len(calls) > 1:
            raise ValueError("unexpected extra frontend read")
        return KubeResult(True, body)

    lifecycle = SimpleNamespace(_run=read)
    window = {"min_seconds": 0, "max_seconds": 0}
    since = "2025-01-01T00:00:00Z"
    if extended:
        stats, _, snapshot = route_prompt.observe(lifecycle, since, **window)
    else:
        stats = remediate.observe(lifecycle, since, **window)
        snapshot = None
    return stats, snapshot, calls


def _pair(rows):
    body = "\n".join(json.dumps(r, separators=(",", ":"), allow_nan=False) for r in rows)
    baseline, _, first = _read(body, False)
    extended, snapshot, second = _read(body, True)
    if (
        len(first) != 1
        or first != second
        or baseline != extended
        or remediate.describe(baseline, checkout=True) != remediate.describe(extended, checkout=True)
        or baseline.get("observation_error")
    ):
        raise ValueError("route counts changed the original observation or log reads")
    return baseline, snapshot, len(first), len(second)


def _evidence(raw, logs):
    """Use each pinned task and its actual Locust events to check the independent server log."""
    series = defaultdict(list)
    clients = 0
    ids = set()
    for task, client, visit in zip(journey_trace._TASKS, raw, logs, strict=True):
        if task not in ("viewCart", "addToCart", "checkout"):
            raise ValueError("unknown client task")
        checkout = [_ORDER] if task == "checkout" else []
        wanted = [_VIEW] if task == "viewCart" else [_PRODUCT, _ADD, _VIEW, *checkout]
        terminal = [_VIEW] if task == "viewCart" else [_PRODUCT, ("POST", "/cart", 500), *checkout]
        events = client["requests"]
        actual = [(e["method"], e["route"], e["status"]) for e in events]
        if actual != terminal or any(
            type(e["status"]) is not int or e["error"] is not (e["status"] >= 400) for e in events
        ):
            raise ValueError("unexpected client operation or terminal status")
        clients += len(events)
        server = journey._http(visit)
        if [(e["method"], e["route"], e["status"]) for e in server] != wanted:
            raise ValueError("frontend requests differ from the synchronized tasks")
        for row in server:
            label = "GET /product/*" if row["route"] == "/product" else row["method"] + " " + row["route"]
            series[label].append(row["ms"])
        for row in visit:
            if row.get("message") == "request complete":
                key = row["http.req.id"]
                if key in ids:
                    raise ValueError("reused frontend request")
                ids.add(key)
    if clients != 15 or len(ids) != 19:
        raise ValueError("unexpected number of operations or completions")
    return clients, series


def _check(raw, logs):
    if len(raw) != 9 or len(logs) != 9:
        raise ValueError("incomplete synthetic burst")
    sessions = set()
    for visit in logs:
        session = visit[0].get("session") if visit else None
        if (
            not isinstance(session, str)
            or not _SESSION.fullmatch(session)
            or session in sessions
            or any(row.get("session") != session for row in visit)
        ):
            raise ValueError("expected independent synthetic sessions only")
        sessions.add(session)

    # Negative control first. No probe labels are changed in the monitor.
    original, excluded, _, _ = _pair(row for visit in logs for row in visit)
    if original["requests"] != 0 or excluded is not None:
        raise ValueError("a synthetic probe entered the user observation")
    clients, series = _evidence(raw, logs)
    # Clone exactly one field per row. Each visit stays distinct and both
    # observers see the identical window, including actions and errors.
    visitors = ({**row, "session": f"visitor-{i}"} for i, visit in enumerate(logs) for row in visit)
    stats, snapshot, baseline_reads, extended_reads = _pair(visitors)
    if (
        not route_snapshot.validate(stats, snapshot)
        or stats["requests"] != 19
        or stats["http_500"] != 9
        or stats["checkout_succeeded"] != 2
        or stats["duplicate_requests"]
        or stats["invalid_requests"]
        or set(series) != set(_EXPECTED)
    ):
        raise ValueError("missing or inconsistent native frontend sample")
    routes, latency = {}, {}
    for label, (n, status) in _EXPECTED.items():
        values = series[label]
        row = snapshot["routes"][label]
        if len(values) != n or row["n"] != n or row[f"s{status // 100}"] != n:
            raise ValueError("route counts disagree with the frontend log")
        timing = {
            "min_ms": min(values),
            "max_ms": max(values),
            "eq100": values.count(100),
            "gt100": sum(v > 100 for v in values),
            "ge180": sum(v >= 180 for v in values),
            "ge1000": sum(v >= 1000 for v in values),
            "ge180_5xx": sum(v >= 180 and status >= 500 for v in values),
        }
        if any(row[k] != value for k, value in timing.items()):
            raise ValueError("route latency distribution differs from the native measurements")
        routes[label] = {"n": n, "status": status}
        latency[label] = timing
    return {
        "sessions": len(sessions),
        "client_requests": clients,
        "frontend_completions": stats["requests"],
        "probe_requests_counted": original["requests"],
        "baseline_reads": baseline_reads,
        "extended_reads": extended_reads,
        "identical_observation": True,
        "routes": routes,
    }, latency


def run(source, python, repeats):
    if (
        type(repeats) is not int
        or not 1 <= repeats <= 10
        or source is None
        or not Path(source).is_dir()
        or python is None
        or not Path(python).is_file()
    ):
        raise ValueError("expected local pinned sources, client interpreter and 1 to 10 repeats")
    source, python = Path(source).absolute(), Path(python).absolute()
    timing = []
    per_burst = None
    with TemporaryDirectory(prefix="route-poll-") as tmp:
        root = Path(tmp) / "lab"
        upstream.copy_sources(root, source)
        journey._prepare(source, root)
        runtime.offline_build(root, journey="as_is")
        with runtime.services(root, root / "probe.control", root / "events.jsonl", amounts=True) as url:
            journey._trial(root, python, url, "as_is", "normal")
            for _ in range(repeats):
                # No collector, synthetic response headers or custom frontend log fields.
                raw, logs = journey_trace.collect_burst(root, python, url, capture_headers=False)
                counts, distribution = _check(raw, logs)
                if per_burst is not None and counts != per_burst:
                    raise ValueError("unstable route counts across repeated bursts")
                per_burst = counts
                timing.append(distribution)
    return {
        "schema": "route-poll-v1",
        "synthetic": True,
        "mode": route_prompt.MODE,
        "upstream": upstream.REVISION,
        "repeats": repeats,
        "per_burst": per_burst,
        "ge180_5xx_per_burst": [sum(r["ge180_5xx"] for r in burst.values()) for burst in timing],
        "latency": timing,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--client-python", type=Path, required=True)
    cli.add_argument("--repeats", type=int, default=1)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink() or not args.out.parent.is_dir():
        cli.error("choose a new file in an existing directory")
    report = run(args.source, args.client_python, args.repeats)
    _write(args.out, report)
    print(f"verified {args.repeats} local bursts with 19 frontend completions each")


if __name__ == "__main__":
    main()
