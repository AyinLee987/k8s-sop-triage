"""Adjacent checkout messages on a single verified page. No order or RPC linkage."""

from __future__ import annotations

from triage import (
    grading_feedback,
    holmes_io,
    log_claim_evidence,
    log_funnel,
    log_pages,
    log_stages,
    payment_review,
    trajectory,
    turn_replay,
)
from triage.frontend_events import app_source
from triage.log_preview import split_output
from triage.log_time import timestamp_ns

_CO = "checkoutservice"


def _read(body, pod):
    stamps, labels = [], []
    for line in body.splitlines():
        row = holmes_io.parse_object(line.removeprefix(f"{pod}/server: "))
        msg = row.get("message")
        clock = timestamp_ns(row.get("timestamp"))
        if (
            not isinstance(msg, str)
            or not app_source(row)
            or row.get("severity") != "info"
            or row.get("level", "info") != "info"
            or row.get("namespace", "boutique") != "boutique"
            or any(row.get(k, pod) != pod for k in ("pod", "pod_name", "hostname"))
            or "time" in row
            or clock is None
            or (stamps and stamps[-1] > clock)
        ):
            return None
        # Leave non-marker rows in place. Two markers separated by another
        # visible line are not neighbours, even if that line is irrelevant.
        label = next((k for k, prefix in enumerate(payment_review._ORDER) if msg.startswith(prefix)), None)
        i = len(stamps)
        if i < len(payment_review._BOOT) and msg.startswith(payment_review._BOOT[i]):
            label = -1
        stamps.append(clock)
        labels.append(label)
    return stamps, labels


def _blocks(labels):
    """Describe only the shape of visible rows under a serial start / paid / sent convention.

    Assign a shape only to *balanced* pages. Never assume that a truncated
    prefix or a filtered interval began with zero ongoing requests.
    """
    if None in labels:
        return {}
    spans = {}
    opened = paid = 0
    boot = len(payment_review._BOOT)
    start = boot if labels[:boot] == [-1] * boot else 0
    for pos, kind in enumerate(labels[start:], start):
        if kind == 0:
            opened += 1
        elif kind == 1 and opened:
            opened -= 1
            paid += 1
        elif kind == 2 and paid:
            paid -= 1
        else:
            return {}
        if not opened and not paid:
            shape = "triplet" if pos - start == 2 else "interleaved"
            for index in range(start, pos + 1):
                spans[index] = shape
            start = pos + 1
    return {} if opened or paid else spans


def measure(event, params, counts, body, footer):
    """Only adjacent positive observations. Unknown log shapes do not authorize skipping lines."""
    if event.get("service") != _CO or not body or len(body) > 1_000_000:
        return None
    try:
        rows = _read(body, params["pod_name"])
    except (ValueError, RecursionError, OverflowError):
        return None
    if not rows:
        return None
    stamps, labels = rows
    if not stamps or len(stamps) != counts[1] or not log_pages.times_fit(params, footer, stamps[0], stamps[-1]):
        return None
    spans = _blocks(labels)
    gaps = [
        {"paid_line": i + 1, "gap_ns": stamps[i + 1] - stamps[i], "shape": spans.get(i, "partial")}
        for i in range(len(labels) - 1)
        if labels[i] == 1 and labels[i + 1] == 2
    ]
    if not gaps:
        return None
    return {
        "call": event["call"],
        "visible_from": event["visible_from"],
        "shown": counts[1],
        "available": counts[2],
        "omitted": counts[3],
        "filtered": bool(params["filter"] or params["exclude_filter"]),
        "starts": labels.count(0),
        "paid": labels.count(1),
        "sent": labels.count(2),
        "gaps": gaps,
    }


def _marker_totals(params, data):
    """Admit paired offsets for observed checkout markers only, never for a retry or edit."""
    if not log_pages._paired_relative(params):
        return log_funnel.visible_totals(params, data)
    if log_stages._request_service(params) != _CO or not isinstance(data, str):
        return None
    totals = log_funnel._formatted_totals(params, data)
    if not totals or totals["multiple_containers"]:
        return None
    _, footer = split_output(data.replace("\r\n", "\n").lstrip("\n"))
    if not log_pages._time_bounds(params, footer, require_closed=True):
        return None
    return totals


def inspect(raw):
    if grading_feedback.FIELDS.intersection(raw):
        raise ValueError("unsupported feedback")
    trace = trajectory.review(raw)
    if trace["state"] not in {"review", "no_flags"}:
        return {"state": "abstain", "rpc_linked": False, "pages": []}
    if not turn_replay.project(raw, trace)["available"]:
        raise ValueError("cannot verify checkout trace")
    history = holmes_io.evidence_history(raw)
    requests, replies = holmes_io.completed_tools(history)
    checked = log_claim_evidence._pages(raw, trace, {_CO}, requests, replies, count_visible=_marker_totals)
    pages = []
    for event, params, counts in checked:
        data = raw["tool_calls"][event["call"] - 1]["result"]["data"]
        body, footer = split_output(data.replace("\r\n", "\n").lstrip("\n"))
        if footer and (page := measure(event, params, counts, body, footer)):
            pages.append(page)
    return {"state": "ready", "rpc_linked": False, "pages": pages}
