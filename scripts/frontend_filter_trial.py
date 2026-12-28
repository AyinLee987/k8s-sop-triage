"""In-memory replay of fixed route filters on a single real frontend read.

The caller supplies the pinned filter API and a guarded read-only kubectl adapter.
Return only counts. Never evaluate filters from an archive or run a log command
constructed by the agent under review.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from types import SimpleNamespace

from scripts import frontend_reread as source
from triage import remediate, route_counts, route_snapshot

need = source.need
S = source.NS
CART = "GET /cart"
VERB = route_counts.ROUTES["POST /cart"].replace("POST", "GET")
SWITCH = "POST /setCurrency"
LABELS = tuple(route_counts.ROUTES)
MODES = ("before", "after", "before_get", "after_get", "mixed")


def route(method, path):
    if method == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", path):
        return "GET /product"
    name = f"{method} {path}"
    return name if name in LABELS and name != "GET /product" else "other"


def baseline(body, end):
    seen = []
    client = SimpleNamespace(_run=lambda *_: SimpleNamespace(ok=True, stdout=body))
    stats = remediate.observe(
        client,
        source.stamp(end - 165),
        min_seconds=0,
        max_seconds=0,
        span_from_since=True,
        on_sample=lambda *args: seen.append(args),
    )
    need(not stats.get("observation_error") and len(seen) == 1, "observation")
    data, requests, raw = seen[0]
    snap = route_snapshot.capture(data, requests, raw)
    need(snap and raw == body, "snapshot")
    table = {}
    for r in requests:
        need(r.request_id and r.request_id not in table, "identity")
        table[r.request_id] = (route(r.method, r.path), r.took_ms)
    totals = {}
    for name in (*LABELS, "other"):
        values = [ms for label, ms in table.values() if label == name]
        totals[name] = [
            len(values),
            sum(t >= 100 for t in values),
            sum(t >= 180 for t in values),
            sum(t >= 1000 for t in values),
        ]
        ref = snap["routes"]["GET /product/*" if name == "GET /product" else name]
        need(
            totals[name]
            == [ref["n"], ref["eq100"] + ref["gt100"], ref["ge180"], ref["ge1000"]],
            "route counts",
        )
    return table, totals


def match(api, logs, pod, end, pattern):
    params = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name=pod,
        filter=pattern,
        start_time=source.stamp(end - 165),
        end_time=source.stamp(end),
    )
    need(params.limit is None, "limit")
    filtered, n, fallback, _, removed, excluded = api.filter_logs(logs.copy(), params)
    compiled = re.compile(pattern, re.IGNORECASE)
    before = {i for i, x in enumerate(logs) if compiled.search(x.content)}
    indices = {id(x): i for i, x in enumerate(logs)}
    after = {indices[id(x)] for x in filtered}
    need(
        not fallback
        and not excluded
        and n == len(after)
        and len(before) == len(logs) - removed
        and after <= before,
        "filter",
    )
    # Check the historical one-line limit without treating it as the count.
    limited, available, *_ = api.filter_logs(
        logs.copy(), params.model_copy(update={"limit": 1})
    )
    need(available == n and limited == filtered[-1:], "limit counts")
    return before, after


def completion(body):
    if not body.lstrip().startswith("{"):
        return None
    row = json.loads(body)
    if row.get("message") != "request complete":
        return None
    return row["http.req.id"], row["http.req.method"], row["http.req.path"]


def measure(hits, rows, core, reference):
    """Compare (request, route) occurrences; a bad label can both add and miss."""
    truth = {(key, kind) for key, (kind, _) in reference.items() if kind != "other"}
    found = Counter()
    count = Counter()
    post = 0
    for label, i in hits:
        row = rows[i]
        if row and label == CART and row[1:] == ("POST", "/cart"):
            post += 1
        if i not in core:
            count["outside"] += 1
        elif not row:
            count["not_completion"] += 1
        elif row[0] not in reference:
            count["nonuser"] += 1
        else:
            key, method, path = row
            actual = reference[key][0]
            need(actual == route(method, path), "conflict")
            found[key, label] += 1
            if actual != label:
                wrong = "method" if route(label.split()[0], path) == label else "path"
                count[wrong] += 1
            elif found[key, label] > 1:
                count["duplicate"] += 1
    kept = len(truth & found.keys())
    extra, missing = len(hits) - kept, len(truth) - kept
    need(extra == count.total(), "extra")
    return {
        "n": len(hits),
        "extra": extra,
        "missed": missing,
        "net": extra - missing,
        "post_in_get": post,
        "repeated_core_ids": found.total() - len({k for k, _ in found}),
        "causes": dict(sorted(count.items())),
    }


def evaluate(api, pod, lines, end):
    # Use (start, end] for disjoint reference windows. The pinned reader's
    # own inclusive millisecond range remains intact and is compared below.
    chunk = [(t, line) for t, line in lines if (end - 195) * S < t <= (end + 30) * S]
    core = {i for i, (t, _) in enumerate(chunk) if (end - 165) * S < t <= end * S}
    content = [line.split(" ", 1)[1] for _, line in chunk]
    body = "\n".join(x for i, x in enumerate(content) if i in core) + "\n"
    ref, table = baseline(body, end)
    rows = [completion(x) for x in content]
    full = [
        (route(row[1], row[2]), i)
        for i, row in enumerate(rows)
        if i in core and row and route(row[1], row[2]) != "other"
    ]
    labeled = "\n".join(f"[{pod}/server] {line}" for _, line in chunk)
    logs = api._parse_kubectl_logs(None, labeled).logs
    need(
        len(logs) == len(rows)
        and all(
            log.timestamp_ms and log.content == x
            for log, x in zip(logs, content, strict=True)
        ),
        "alignment",
    )
    calls = {}
    boundary = {}
    for label, pattern in [*route_counts.ROUTES.items(), ("limited", VERB)]:
        for three, suffix in enumerate(("", route_counts.THREE)):
            before, after = match(api, logs, pod, end, pattern + suffix)
            calls[label, three] = (before, after)
            if not three:
                boundary[label] = len((before & core) ^ after)
    out = {}
    for mode in MODES:
        hits = []
        triples = 0
        for label in LABELS:
            condition = "limited" if mode.endswith("_get") and label == CART else label
            step = int(
                mode.startswith("after") or (mode == "mixed" and label == SWITCH)
            )
            hits.extend((label, i) for i in calls[condition, 0][step])
            triples += len(calls[condition, 1][step])
        out[mode] = {**measure(hits, rows, core, ref), "three_digits": triples}
    return {
        "routes": table,
        "structured": measure(full, rows, core, ref),
        "boundary": boundary,
        "modes": out,
    }


def read_windows(run):
    pods = source.snapshot(run)
    need(len(pods) == 1, "single pod")
    pod = next(iter(pods))
    end = int(time.time()) - 35
    page = run(
        "logs",
        pod,
        "-n",
        "boutique",
        "-c",
        "server",
        "--timestamps=true",
        "--tail=-1",
        "--since-time=" + source.stamp(end - 535),
    )
    need(len(page.encode("utf8")) <= route_snapshot.MAX_BYTES, "size")
    need(source.snapshot(run) == pods, "changed replica")
    lines = [(source.split(line)[0], line) for line in page.splitlines()]
    stamps = [t for t, _ in lines]
    need(
        stamps and min(stamps) <= (end - 525) * S and max(stamps) >= (end + 30) * S,
        "coverage",
    )
    return pod, lines, (end - 330, end - 165, end)


def trial(api, run):
    pod, lines, ends = read_windows(run)
    return [evaluate(api, pod, lines, end) for end in ends]
