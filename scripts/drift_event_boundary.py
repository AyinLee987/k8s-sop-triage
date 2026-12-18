"""Test two reviewed absence claims against visible application events, not failed queries.

Offline sensitivity analysis only. The original report gives a second of the
day without a date, offset or rounding rule. An unseen event remains unknown.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import (
    clock_evidence,
    decision_drift,
    dispatch_review,
    holmes_io,
    log_funnel,
    log_pages,
    log_preview,
    log_stages,
    query_review,
    tool_coach,
    tool_retry_context,
    trajectory,
    turn_replay,
)
from triage.log_time import NS
from triage.redecision import require

_DAY = 86400 * NS
_TOOL = "fetch_pod_logs"
_SERVICES = ("paymentservice", "emailservice")
_CHARGE = "PaymentService#Charge invoked with request "
_MAIL = re.compile(r"A request to send order confirmation email to \S+ has been received\.")


def _event(line, pod, service):
    """Keep only application receipt records. A success or startup is not an invocation."""
    match = clock_evidence._event(line, pod, service)
    if not match:
        return None
    stamp, kind = match
    row = holmes_io.parse_object(line)
    if row.get("name") != service + "-server":
        return None
    if service == "paymentservice":
        if (
            kind != "charge"
            or row.get("hostname") != pod
            or row.get("severity") != "info"
            or set(row) != {"name", "hostname", "severity", "pid", "time", "message"}
            or type(row["pid"]) is not int
            or row["pid"] <= 0
        ):
            return None
        try:
            if not holmes_io.parse_object(row["message"].removeprefix(_CHARGE)):
                return None
        except (ValueError, RecursionError):
            return None
    elif (
        service != "emailservice"
        or row.get("severity") != "INFO"
        or set(row) - {"name", "severity", "timestamp", "message", "taskName"}
        or type(row.get("timestamp")) not in (float, int)
        or not _MAIL.fullmatch(row["message"])
    ):
        return None
    return stamp


def _page(params, request, reply, service):
    if not tool_retry_context._plain(request, reply) or reply.get("status", "success") != "success":
        return None
    state, text = turn_replay.visible_body(params, reply, _TOOL)
    if state != "verified" or not (counts := log_funnel.visible_totals(params, text)):
        return None
    if counts["multiple_containers"] or params["filter"] or params["exclude_filter"]:
        return None
    body, footer = log_preview.split_output(text.replace("\r\n", "\n").lstrip("\n"))
    bounds = log_pages._time_bounds(params, footer, require_closed=False)
    if not bounds or not log_pages._source(footer, params):
        return None
    start, end, _ = bounds
    if start is None or end is None or start // _DAY != end // _DAY:
        return None
    lines = body.splitlines()
    if len(lines) != counts["shown"]:
        return None
    events = []
    for n, line in enumerate(lines, 1):
        stamp = _event(line, params["pod_name"], service)
        if stamp is not None and start <= stamp <= end:
            events.append((n, stamp))
    return start // _DAY, counts, events


def _seconds(clock):
    require(isinstance(clock, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", clock))
    hour, minute, second = map(int, clock.split(":"))
    return (hour * 3600 + minute * 60 + second) * NS


def compare(history, service, pod, clock):
    """All same-target pages, independent of any draft filter warning. Never count orders."""
    require(service in _SERVICES and isinstance(pod, str))
    threshold = _seconds(clock)
    decision_drift._prefix(history, False)
    submitted, _ = dispatch_review._inventory(history)
    require(not history[-1].get("tool_calls"))
    pages, dates = [], set()
    for pos, req, reply in tool_coach._arrivals(history[:-1], latest_only=False):
        fn = req["function"]
        if fn["name"] != _TOOL:
            continue
        args = query_review._object(fn["arguments"])
        if log_stages._scope(args) != service or args["pod_name"] != pod:
            continue
        if not (page := _page(args, req, reply, service)):
            continue
        day, counts, events = page
        dates.add(day)
        after = [
            {"line": n, "delta_ns": stamp - day * _DAY - threshold}
            for n, stamp in events
            if stamp > day * _DAY + threshold
        ]
        pages.append(
            {
                **pos,
                "shown": counts["shown"],
                "omitted": counts["available"] - counts["shown"],
                "receipt_markers": len(events),
                "after_tick": after,
            }
        )
    require(len(dates) <= 1)
    hits = [(p["visible_from"], r["delta_ns"]) for p in pages for r in p["after_tick"]]
    return {
        "submitted": submitted,
        "first_after_tick": min((turn for turn, _ in hits), default=None),
        "first_after_second": min((turn for turn, delta in hits if delta >= NS), default=None),
        "pages": sorted(pages, key=lambda p: p["issued"]),
    }


def _reviewed_fields(history):
    # These two fields and their interpretations were reviewed on the frozen
    # learning record. Do not infer a denial from the presence of a clock.
    report = trajectory.parse_report({"result": history[-1]["content"]})
    require(report and len(report["not_causes"]) >= 2)
    rows = {}
    for index, service in enumerate(_SERVICES):
        clause = report["not_causes"][index]
        target = re.fullmatch(
            rf"boutique/Deployment/{service} \+ pod ({service}(?:-[a-z0-9]+)+)", clause["object"]
        )
        clocks = re.findall(r"(?<![0-9:])[0-9]{2}:[0-9]{2}:[0-9]{2}(?![0-9:.])", clause["why"])
        require(target and len(clocks) == 1)
        rows[f"not_causes.{index}"] = {"service": service, **compare(history, service, target[1], clocks[0])}
    return rows


def _withhold(history, before):
    """Separate losing the last witness from losing only the earliest one."""
    _, issued = dispatch_review._inventory(history)
    effects = {
        field: {k: {"lost": [], "later": []} for k in ("first_after_tick", "first_after_second")}
        for field in before
    }
    count = 0
    for i, message in enumerate(history):
        if message["role"] != "tool":
            continue
        copy = list(history)
        copy[i] = {**message, "content": "[withheld]"}
        after = _reviewed_fields(copy)
        for field, tests in effects.items():
            for key, changes in tests.items():
                first, remaining = before[field][key], after[field][key]
                if first == remaining:
                    continue
                require(first is not None and (remaining is None or remaining > first))
                changes["lost" if remaining is None else "later"].append(issued[message["tool_call_id"]])
        count += 1
    require(count == len(issued))
    return {"trials": count, "effects_by_issued": effects}


def collect():
    # histories() verifies the manifest of all 24 fixed learning inputs.
    (history,) = [h for name, h, _ in redecision.histories() if name == "FL05-r1"]
    claims = _reviewed_fields(history)
    return {
        "run": "FL05-r1",
        "assumption": "same_utc_day_as_each_page",
        "claims": claims,
        "withheld_replies": _withhold(history, claims),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - do not echo private report or tool content
        sys.exit("Could not verify the selected learning report.")
