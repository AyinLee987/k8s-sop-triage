"""Compare application and collection times without keeping request details."""

import time
from collections import Counter, defaultdict
from io import StringIO
from math import ceil
from statistics import median

from scripts import frontend_reread as stream
from scripts.route_gate_review import measure
from triage import remediate, window_exposure
from triage.holmes_io import parse_object
from triage.log_time import timestamp_ns

MS = 1_000_000
BANNER = "env platform is either empty or invalid"


def prepare(pages, end):
    records = defaultdict(lambda: defaultdict(list))
    for pod, page in pages.items():
        for line in page.splitlines():
            ns, raw = stream.split(line)
            if (
                not (end - 165) * stream.NS <= ns <= end * stream.NS
                or not raw.strip()
                or raw == BANNER
            ):
                continue
            item = parse_object(raw)
            label = item.get("message")
            if label in ("request started", "request complete"):
                records[item.get("http.req.id")][label].append((pod, ns, item))
    return records


def identity(event):
    return (
        event.get("session"),
        event.get("http.req.method"),
        event.get("http.req.path"),
    )


def profile(rows, records):
    counts = Counter()
    delays = []
    for r in rows:
        counts["total"] += 1
        group = records.get(r.request_id, {})
        done = group.get("request complete", [])
        starts = group.get("request started", [])
        if len(done) != 1 or not r.request_id or r.end_ns is None:
            counts["ambiguous_end"] += 1
            continue
        pod, ns, item = done[0]
        stream.need(
            identity(item) == (r.session, r.method, r.path)
            and timestamp_ns(item["timestamp"]) == r.end_ns,
            "binding",
        )
        delays.append(ns - r.end_ns)
        if not starts:
            counts["missing"] += 1
            continue
        if len(starts) > 1:
            counts["multiple"] += 1
            continue
        origin, _, event = starts[0]
        begin = timestamp_ns(event.get("timestamp"))
        if (
            pod != origin
            or identity(event) != identity(item)
            or not r.session
            or not r.method
            or begin is None
            or type(item.get("http.resp.took_ms")) is not int
        ):
            counts["mismatch"] += 1
            continue
        if r.end_ns <= begin:
            counts["not_ordered"] += 1
            continue
        residual = r.end_ns - begin - item["http.resp.took_ms"] * MS
        counts["paired"] += 1
        counts["compatible"] += 0 <= residual < MS
        counts["wider"] += -5 * MS <= residual < 6 * MS
        counts["shorter"] += residual < 0
        counts["longer"] += residual >= MS
    return dict(counts), (
        [median(delays), sorted(delays)[ceil(0.95 * len(delays)) - 1], max(delays)]
        if delays
        else []
    )


def independent(rows, target, slack):
    # Work backward from the two possible extreme endpoints and the duration floor/ceiling.
    result = Counter()
    for r in rows:
        lo = r.end_ns - slack
        hi = r.end_ns + slack
        low_start = lo - (int(r.took_ms) + 1) * MS + 1
        high_start = hi - int(r.took_ms) * MS
        if hi < target:
            kind = "early"
        elif lo >= target and high_start < target:
            kind = "crossing"
        elif low_start >= target:
            kind = "inside"
        else:
            kind = "uncertain"
        result[kind] += 1
    return result


def inspect(pages, end, old_capture):
    body = stream.window(pages, end)
    stats, rows, _ = measure(body, end)
    base = old_capture(stats, rows, body)
    replaced = [
        "\n" if line in (BANNER + "\n", BANNER + "\r\n") else line
        for line in StringIO(body)
    ]
    blank = "".join(replaced)
    old = old_capture(stats, rows, blank)
    new = window_exposure.capture(stats, rows, body)
    check, members, _ = measure(blank, end)
    stream.need(
        {**check, "seconds": stats["seconds"]} == stats
        and members == rows
        and remediate._window(body) == remediate._window(blank)
        and old == new,
        "comparison",
    )
    records = prepare(pages, end)
    groups = {}
    for key, slow in (("fast", False), ("slow", True)):
        pick = [r for r in rows if (r.took_ms >= 180) == slow]
        counts, quantiles = profile(pick, records)
        groups[key] = {"counts": counts, "delay_ns": quantiles}
    if new is not None:
        for key, slack in (("nominal", 0), ("sensitivity", 5 * MS)):
            target = (end - 165) * stream.NS
            for category, current in (
                ("requests", rows),
                ("slow", [r for r in rows if r.took_ms >= 180]),
                (
                    "slow_non_error",
                    [
                        r
                        for r in rows
                        if r.took_ms >= 180
                        and r.status < (300 if r.path == remediate.CHECKOUT else 400)
                    ],
                ),
            ):
                wanted = Counter(new[key][category])
                exact = [
                    r
                    for r in current
                    if r.end_ns is not None
                    and r.request_id
                    and r.request_id.isprintable()
                    and all(
                        type(item.get("http.resp.took_ms")) is int
                        and item["http.resp.took_ms"] == r.took_ms
                        for _, _, item in records[r.request_id]["request complete"]
                    )
                ]
                known = Counter(
                    {k: wanted[k] for k in ("early", "uncertain", "crossing", "inside")}
                )
                stream.need(
                    sum(wanted.values()) == len(current)
                    and known == independent(exact, target, slack),
                    "categories",
                )
    return {
        "notices": sum(x in (BANNER + "\n", BANNER + "\r\n") for x in StringIO(body)),
        "original": base is not None,
        "blank": old is not None,
        "fixed": new is not None,
        "groups": groups,
        "result": new,
    }


def trial(run, baseline):
    pods = stream.snapshot(run)
    end = int(time.time()) - 3
    pages, _ = stream.fetch(run, pods, end, 16 * 1024**2)
    stream.need(stream.snapshot(run) == pods, "changed")
    return inspect(pages, end, baseline)
