"""Offline counts for the 24 FL learning histories. No identifiers exported.

Only the two observed ID filter forms are recognized. Other expressions,
failed requests and prose need manual review. Pod names cannot link instances.
"""

import csv
import re
import sys
from collections import Counter, defaultdict

from scripts import log_source_claims as source
from triage import holmes_io, log_funnel, log_preview, log_stages, tool_evidence
from triage.frontend_events import boutique_row
from triage.log_time import timestamp_ns

UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
HEADER = (
    "case",
    "calls",
    "error",
    "unread",
    "no_args",
    "include",
    "gap",
    "time_in_gap",
    "time_any",
    "cap",
    "excluded",
    "front_ids",
    "multi_event",
    "both",
    "request_filters",
    "session_filters",
    "time_request",
    "prior_complete",
)


def counts(page):
    matched, excluded = page["matched"], page["excluded"]
    shown, available = page.get("shown", 0), page.get("available", 0)
    if not 0 <= shown <= available <= matched - excluded <= matched <= page["total"]:
        raise ValueError("impossible stage")
    return (
        matched > shown,
        matched - excluded > available,
        available > shown,
        excluded > 0,
    )


def read(call, response):
    """Only after source.receipts has matched echo, archive, Pod and query."""
    sent = holmes_io.parse_object(call["function"]["arguments"])
    p = log_stages.log_parameters(sent)
    issue, body = tool_evidence.unpack(
        response["content"], sent, call["id"], source.LOG, require_echo=True
    )
    if issue or not log_stages._request_service(p):
        return None
    page = log_funnel._formatted_totals(
        p, body, stages=True, followup=True
    ) or log_stages._formatted_empty(p, body)
    if not page:
        return None
    text = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))[0]
    if len(text.splitlines()) != page.get("shown", 0):
        raise ValueError("delivery")
    return p, page, text


def events(p, page, text):
    pod = p["pod_name"]
    if not pod.startswith("frontend-") or page["multiple_containers"]:
        return
    for line in text.splitlines():
        try:
            obj = holmes_io.parse_object(line)
        except (ValueError, RecursionError):
            continue
        rid, session, msg = (obj.get(k) for k in ("http.req.id", "session", "message"))
        stamp = timestamp_ns(obj.get("timestamp"))
        if (
            boutique_row(obj, pod)
            and isinstance(rid, str)
            and re.fullmatch(UUID, rid)
            and isinstance(msg, str)
            and msg
            and stamp is not None
        ):
            yield rid, session, msg, stamp


def target(value, prior, sessions):
    if not value or not re.fullmatch(rf"(?:{UUID}|[0-9a-f]{{8}})", value):
        return None, None
    ids = [r for r in prior if r.startswith(value)]
    matches = [s for s in sessions if s.startswith(value)]
    if len(ids) + len(matches) != 1:
        return "ambiguous", None
    return ("request", ids[0]) if ids else ("session", matches[0])


def inventory(history, archive):
    requests = [
        c
        for m in history
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or []
        if c["function"]["name"] == source.LOG
    ]
    replies = {m["tool_call_id"]: m for m in history if m["role"] == "tool"}
    totals = Counter()
    seen = defaultdict(lambda: defaultdict(set))
    sessions = defaultdict(set)
    pending = []
    for c, (turn, arrived, state) in zip(
        requests, source.receipts(history, archive), strict=True
    ):
        totals["calls"] += 1
        try:
            holmes_io.parse_object(c["function"]["arguments"])
        except (ValueError, RecursionError):
            totals["no_args"] += 1
        if state == "failed":
            totals["error"] += 1
            continue
        data = read(c, replies[c["id"]]) if state == "equal" else None
        if not data:
            totals["unread"] += 1
            continue
        p, page, text = data
        pod = p["pod_name"]
        inc = bool(p["filter"])
        gap, timing, cap, excluded = counts(page)
        totals.update(
            {
                "include": inc,
                "gap": inc and gap,
                "time_in_gap": inc and timing,
                "time_any": timing,
                "cap": cap,
                "excluded": excluded,
            }
        )
        pending.append(
            (turn, arrived, pod, p["filter"], timing, list(events(p, page, text)))
        )

    for _, arrived, pod, _, _, rows in pending:
        for rid, session, msg, stamp in rows:
            seen[pod][rid].add((arrived, msg, stamp))
            if isinstance(session, str) and re.fullmatch(UUID, session):
                sessions[pod].add((arrived, session))

    for turn, _, pod, value, timing, _ in pending:
        if not value:
            continue
        prior = {r: {m for a, m, _ in ev if a <= turn} for r, ev in seen[pod].items()}
        kind, key = target(
            value,
            [r for r in prior if prior[r]],
            {s for a, s in sessions[pod] if a <= turn},
        )
        if kind == "ambiguous":
            raise ValueError("review unmatched identifier")
        if kind == "request":
            totals["request_filters"] += 1
            totals["time_request"] += timing
            totals["prior_complete"] += "request complete" in prior[key]
        if kind == "session":
            totals["session_filters"] += 1

    for group in seen.values():
        for ev in group.values():
            totals["front_ids"] += 1
            totals["multi_event"] += len({(m, t) for _, m, t in ev}) > 1
            totals["both"] += {"request started", "request complete"} <= {
                m for _, m, _ in ev
            }
    return totals


if __name__ == "__main__":
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(HEADER)
    for case, history, archive in sorted(source.ordered()):
        row = inventory(history, archive)
        writer.writerow([case, *(int(row[name]) for name in HEADER[1:])])
