"""Measure window drift and per-pod display loss. All frontend log bodies stay in memory."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from types import SimpleNamespace

from triage import remediate, route_snapshot

NS = 1_000_000_000
CATEGORIES = ("all", "slow_not_5xx", "errors", "slow_errors")
CONDITIONS = ("reread", "fixed", "fixed100", "shift", "shift100")


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def stamp(second):
    return datetime.fromtimestamp(second, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def split(line):
    prefix, sep, body = line.partition(" ")
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z", prefix)
    need(match and sep, "timestamp")
    second = int(datetime.fromisoformat(match[1] + "Z").timestamp())
    return second * NS + int((match[2] or "").ljust(9, "0")), body


def window(pages, end):
    return "\n".join(
        body
        for page in pages.values()
        for stamp_ns, body in map(split, page.splitlines())
        if (end - 165) * NS <= stamp_ns <= end * NS
    )


def render(api, pages, end, limit):
    # Use only pinned current-stream parsing, filtering and formatting. No tool or model invocation.
    chunks = []
    for pod, text in sorted(pages.items()):
        labeled = "\n".join(f"[{pod}/server] {line}" for line in text.splitlines())
        parsed = api._parse_kubectl_logs(None, labeled)
        need(
            len(parsed.logs) == len(text.splitlines())
            and all(l.timestamp_ms for l in parsed.logs),
            "parse",
        )
        kwargs = {} if limit is None else {"limit": limit}
        params = api.FetchPodLogsParams(
            namespace="boutique",
            pod_name=pod,
            filter="request complete",
            start_time=stamp(end - 165),
            end_time=stamp(end),
            **kwargs,
        )
        need(params.limit == limit, "limit")
        kept, before, *_ = api.filter_logs(parsed.logs, params)
        need(len(kept) == (min(limit, before) if limit else before), "display")
        chunks.append(api.format_logs(kept, False))
    return "\n".join(chunks)


def rows(body):
    page, _, _, duplicates, invalid, _ = remediate._window(body)
    need(not invalid and all(r.request_id for r in page), "incomplete")
    return set(page), duplicates


def classify(source):
    return [
        source,
        {r for r in source if r.status < 500 and r.took_ms >= 180},
        {r for r in source if r.status >= 500},
        {r for r in source if r.status >= 500 and r.took_ms >= 180},
    ]


def compare(reference, other):
    # A repeated id with different immutable fields is neither a match nor two different requests.
    joined = reference | other
    need(len({r.request_id for r in joined}) == len(joined), "conflict")
    return {
        key: [len(a & b), len(a - b), len(b - a)]
        for key, a, b in zip(CATEGORIES, classify(reference), classify(other))
    }


def original(body, end):
    captured = []
    source = SimpleNamespace(_run=lambda *_: SimpleNamespace(ok=True, stdout=body))
    stats = remediate.observe(
        source,
        stamp(end - 165),
        min_seconds=0,
        max_seconds=0,
        span_from_since=True,
        on_sample=lambda *args: captured.append(args),
    )
    need(
        not stats.get("observation_error") and stats["requests"] and len(captured) == 1,
        "observation",
    )
    data, requests, raw = captured[0]
    reference, duplicates = rows(body)
    need(
        set(requests) == reference and len(requests) == len(reference) and raw == body,
        "source",
    )
    snapshot = route_snapshot.capture(data, requests, raw)
    tally = list(map(len, classify(reference)))
    if snapshot is not None:
        totals = {
            key: sum(r[key] for r in snapshot["routes"].values())
            for key in ("n", "ge180", "s5", "ge180_5xx")
        }
        need(
            tally
            == [
                totals["n"],
                totals["ge180"] - totals["ge180_5xx"],
                totals["s5"],
                totals["ge180_5xx"],
            ],
            "cross",
        )
    return reference, {
        "reference": tally,
        "duplicates": duplicates,
        "route": snapshot is not None,
    }


def evaluate(api, first, second, end):
    need(first.keys() == second.keys() and 1 <= len(first) <= 5, "pods")
    reference, result = original(window(first, end), end)
    for key in CONDITIONS:
        if key == "reread":
            content = window(second, end)
        else:
            content = render(
                api,
                second,
                end + (30 if key.startswith("shift") else 0),
                100 if key.endswith("100") else None,
            )
        selected, dup = rows(content)
        result[key] = {"duplicates": dup, "counts": compare(reference, selected)}
    return result


def snapshot(run):
    # Only the named frontend image and running, single-container replicas of the local lab.
    data = json.loads(
        run("get", "pods", "-n", "boutique", "-l", "app=frontend", "-o", "json")
    )
    active = {}
    for p in data["items"]:
        m = p["metadata"]
        need(
            not m.get("deletionTimestamp")
            and m["namespace"] == "boutique"
            and re.fullmatch(r"frontend-[a-z0-9]+-[a-z0-9]+", m["name"]),
            "pod",
        )
        need(
            len(p["spec"]["containers"]) == 1
            and len(p["status"]["containerStatuses"]) == 1,
            "containers",
        )
        s = p["status"]["containerStatuses"][0]
        need(
            s["name"] == "server" and s["ready"] is True and "running" in s["state"],
            "ready",
        )
        need(
            p["spec"]["containers"][0]["image"]
            == "us-central1-docker.pkg.dev/google-samples/microservices-demo/frontend:v0.10.3",
            "image",
        )
        active[m["name"]] = (m["uid"], s["containerID"], s["restartCount"])
    need(1 <= len(active) <= 5, "replicas")
    return active


def fetch(run, pods, end, allowance):
    pages = {}
    for pod in sorted(pods):
        page = run(
            "logs",
            pod,
            "-n",
            "boutique",
            "-c",
            "server",
            "--timestamps=true",
            "--tail=-1",
            f"--since-time={stamp(end - 166)}",
        )
        allowance -= len(page.encode("utf8"))
        need(allowance >= 0, "size")
        need(
            page.strip()
            and abs(max(split(x)[0] for x in page.splitlines()) / NS - time.time())
            <= 20,
            "clock_or_traffic",
        )
        pages[pod] = page
    return pages, allowance


def one(api, run):
    pods = snapshot(run)
    t0 = time.monotonic()
    end = int(time.time()) - 3
    first, left = fetch(run, pods, end, route_snapshot.MAX_BYTES)
    need(snapshot(run) == pods, "replica_change")
    time.sleep(max(0, 30 - (time.monotonic() - t0)))
    need(snapshot(run) == pods, "replica_change")
    gap = round(time.monotonic() - t0, 2)
    need(29 <= gap <= 34 and abs((time.time() - end - 3) - gap) < 2, "schedule")
    second, _ = fetch(run, pods, end, left)
    need(snapshot(run) == pods, "replica_change")
    return {"pods": len(pods), "gap": gap, **evaluate(api, first, second, end)}


def trial(api, run):
    started = time.monotonic()
    reports = []
    for i in range(3):
        time.sleep(max(0, started + 40 * i - time.monotonic()))
        try:
            report = one(api, run)
        except (ValueError, RuntimeError, KeyError, TypeError, IndexError) as err:
            # Never copy a line, kubectl diagnostic or untrusted exception to the receipt.
            code = (
                str(err)
                if type(err) is ValueError and re.fullmatch("[a-z_]{1,24}", str(err))
                else "unverified"
            )
            report = {"missing": code}
        print(json.dumps(report), flush=True)
        reports.append(report)
    return reports
