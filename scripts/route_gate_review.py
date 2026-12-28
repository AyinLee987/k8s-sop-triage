"""Explain route-table abstention in an isolated observation, retaining only counts and code locations."""

from __future__ import annotations

import json
import sys
import time
from types import SimpleNamespace

from scripts import frontend_reread as stream
from triage import remediate
from triage import route_snapshot as routes
from triage.holmes_io import parse_object


def measure(body, end):
    captured = []
    fake = SimpleNamespace(_run=lambda *_: SimpleNamespace(ok=True, stdout=body))
    obs = remediate.observe(
        fake,
        stream.stamp(end - 165),
        min_seconds=0,
        max_seconds=0,
        span_from_since=True,
        on_sample=lambda *data: captured.append(data),
    )
    stream.need(
        len(captured) == 1 and obs == captured[0][0] and captured[0][2] == body,
        "unavailable",
    )
    return captured[0]


def gates(stats, records, body):
    failed = []
    watch = {
        f.__code__
        for f in (
            routes.capture,
            routes.eligible,
            routes._same_poll,
            routes.validate,
            routes._joint,
            routes._ranges,
        )
    }

    def profile(frame, event, out):
        if (
            event == "return"
            and frame.f_code in watch
            and (out is None or out is False)
        ):
            failed.append([frame.f_code.co_name, frame.f_lineno])

    original = sys.getprofile()
    try:
        sys.setprofile(profile)
        table = routes.capture(stats, records, body)
    finally:
        sys.setprofile(original)
    try:
        same = routes._same_poll(stats, records, body)
    except (ValueError, RecursionError, TypeError, OverflowError):
        same = "unreadable"
    return {
        "requests": len(records),
        "errors": stats["http_500"],
        "duplicates": stats["duplicate_requests"],
        "health": stats["excluded_health_lines"],
        "legacy": stats["legacy_card_rejected"],
        "eligible": routes.eligible(stats),
        "same_poll": same,
        "table": table is not None,
        "no_session": sum(not r.session for r in records),
        "no_method": sum(not r.method for r in records),
        "no_timestamp": sum(r.end_ns is None for r in records),
        "no_id": sum(not r.request_id for r in records),
        "first_failure": failed[0] if failed and table is None else None,
    }


def evaluate(body, end):
    stats, records, _ = measure(body, end)
    result = gates(stats, records, body)
    retained = []
    rejected = []
    for line in body.split("\n"):
        if line.strip():
            try:
                parse_object(line)
            except (ValueError, TypeError, RecursionError, OverflowError):
                rejected.append(line)
                continue
        retained.append(line)
    result.update(
        nonobjects=len(rejected),
        plain=sum(not l.lstrip().startswith(("{", "[")) for l in rejected),
        completion_signal=sum(remediate._mentions_completion(l) for l in rejected),
    )
    if rejected:
        # Measurement-only contrast. This stream must never replace production input.
        trimmed = "\n".join(retained)
        check, rows, _ = measure(trimmed, end)
        compared = gates(check, rows, trimmed)
        compared.update(
            same_records=records == rows,
            same_summary={**check, "seconds": stats["seconds"]} == stats,
            same_reference=remediate._window(body) == remediate._window(trimmed),
        )
        result["contrast"] = compared
    return result


def controls():
    end = int(time.time()) - 3

    def event(session):
        return json.dumps(
            {
                "message": "request complete",
                "http.req.id": "control",
                "http.req.path": "/cart/checkout",
                "http.req.method": "POST",
                "http.resp.status": 500,
                "http.resp.took_ms": 4,
                "session": session,
                "timestamp": stream.stamp(end - 1),
            }
        )

    normal = event("synthetic")
    cases = [
        evaluate(body, end) for body in [normal, normal + "\nnon-object", event("")]
    ]
    obs, records, body = measure(normal, end)
    # Summary-contract test only: hold the same attributed refusal count fixed.
    base = {**obs, "card_rejected": 1}
    return cases + [
        gates({**base, "legacy_card_rejected": v}, records, body) for v in [0, 1]
    ]


def trial(run):
    reports = []
    started = time.monotonic()
    for i in range(3):
        time.sleep(max(0, started + 40 * i - time.monotonic()))
        pods = stream.snapshot(run)
        end = int(time.time()) - 3
        data, _ = stream.fetch(run, pods, end, routes.MAX_BYTES)
        stream.need(stream.snapshot(run) == pods, "changed")
        result = evaluate(stream.window(data, end), end)
        reports.append(result)
        if not result["table"] and result["first_failure"]:
            break
    return reports
