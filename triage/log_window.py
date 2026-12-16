"""Retrospective log-window checks for linked learning traces. No logs or absolute times leave audit()."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

from triage import log_stages, tool_evidence
from triage.holmes_io import evidence_history
from triage.log_preview import clipped, split_output
from triage.log_time import NS
from triage.log_time import timestamp_ns as _ns
from triage.trajectory import _arguments, _unique_fields, observation_events

GUIDE = {
    "same_second_empty": ("亚秒查询返回空页", "将查询扩至完整秒，保留原过滤参数，再按应用时间核对原窗。"),
    "app_time_outside": ("应用时间全部在窗外", "核对应用与容器时钟及过滤精度，暂缓按这批日志排列因果顺序。"),
    "wider_window_control": (
        "扩大时间窗后找回窗内日志",
        "对照同 Pod、同过滤条件的两次返回，检查此前的空窗推断。",
    ),
}


def _utc_echo(stamp):
    # The metadata explicitly labels these values UTC, unlike the query arguments.
    return _ns(stamp) if stamp and stamp.endswith(("Z", "+00:00")) else None


def _app_time(line, service):
    # Only top-level application fields. A shipping message may itself quote another timestamp.
    try:
        obj = json.loads(line, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        return None
    if not isinstance(obj, dict) or ("timestamp" in obj) == ("time" in obj):
        return None
    value = obj.get("timestamp", obj.get("time"))
    if "time" in obj and service in ("currencyservice", "paymentservice") and type(value) is int:
        if 10**12 <= value < 10**13:
            return value * 10**6
        return None
    return _ns(value)


def _one(pattern, text):
    matches = re.findall(pattern, text, re.MULTILINE)
    return matches[0] if len(matches) == 1 else None


@dataclass(repr=False)
class _Page:
    call: int
    turn: int
    visible: int
    service: str
    scope: str
    signature: str
    executed: int
    start: int | None
    end: int | None
    total: int
    blocked_before_time: bool
    lines: list[tuple[str, int | None]]

    def inside(self, window):
        return {
            line for line, stamp in self.lines if stamp is not None and window.start <= stamp < window.end
        }


def _page(event, args, content, counts, *, wrapped):
    start, end = _ns(args.get("start_time")), _ns(args.get("end_time"))
    fixed = start is not None and end is not None
    if fixed:
        counts["fixed"] += 1
    if fixed and event["status"] == "error":
        counts["failed"] += 1
    elif fixed and event.get("literal_null"):
        counts["literal_null"] += 1
    service = event.get("service")
    if (
        event["status"] not in ("success", "no_data")
        or not event.get("target")
        or not service
        or not event["boutique"]
        or event.get("literal_null")
        or type(args.get("limit")) is not int
        or args["limit"] < 1
        or any(args.get(k) is not None and not isinstance(args[k], str) for k in ("filter", "exclude_filter"))
    ):
        return None
    body, footer = split_output(content.strip())
    footer = footer.replace("\r\n", "\n")
    lines = body.splitlines()
    shown = _one(
        r"^Display: Showing (?:all|latest) ([\d,]+) (?:of [\d,]+ )?(?:filtered )?logs(?: \([\d,]+ omitted\))?$",
        footer,
    )
    total = _one(r"^Total logs found before filtering: ([\d,]+)$", footer)
    executed = _utc_echo(_one(r"^- Query executed at: (\S+) \(UTC\)$", footer))
    pod = _one(r"^- Pod: (\S+)$", footer)
    if (
        clipped(body)
        or not shown
        or not total
        or not re.fullmatch(r"[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3}", shown)
        or not re.fullmatch(r"[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3}", total)
        or int(shown.replace(",", "")) != len(lines)
        or bool(lines) != (event["status"] == "success")
        or executed is None
        or pod != args.get("pod_name")
        or _one(r"^- Namespace: (\S+)$", footer) != "boutique"
        or _one(r"^- Log source: (.+)$", footer) != "Current and previous container logs"
    ):
        return None
    total = int(total.replace(",", ""))
    if total < len(lines) or len(lines) > args["limit"]:
        return None
    blocked_before_time = False
    if fixed and not lines:
        stages = log_stages.parse_page(args, content)
        if stages:
            blocked_before_time = stages["bounds"]["without_window"][1] == 0
        elif wrapped or any(label in footer for label in ("Filtering Applied:", "→", "Result:")):
            # A partial or contradictory stage breakdown is not a legacy summary.
            return None
    if fixed:
        echo = _one(r"^- Log time range: (\S+) \(UTC\) to (\S+) \(UTC\) \(.*\)$", footer)
        if not echo or (_utc_echo(echo[0]), _utc_echo(echo[1])) != (start, end) or start >= end:
            return None
        if end > executed:
            counts["future_end"] += 1
            return None
        counts["checked"] += 1
        counts["checked_" + event["status"]] += 1
    else:
        # A previous relative query can have already exposed an exact line. Its own
        # interval is unknown and it is never used as a fixed-window control.
        if not event.get("start_s") or not event.get("open_end"):
            return None
        start = end = None
    signature = json.dumps(
        {k: v for k, v in args.items() if k not in ("start_time", "end_time")},
        sort_keys=True,
        allow_nan=False,
    )
    return _Page(
        event["call"],
        event["turn"],
        event["visible_from"],
        service,
        pod,
        signature,
        executed,
        start,
        end,
        total,
        blocked_before_time,
        [(line, _app_time(line, service)) for line in lines],
    )


def _pages(record, events, counts):
    messages = evidence_history(record)
    requests = {
        q["id"]: q for m in messages if m.get("role") == "assistant" for q in (m.get("tool_calls") or [])
    }
    responses = {m["tool_call_id"]: m for m in messages if m.get("role") == "tool"}
    for event in events:
        if event["tool"] != "fetch_pod_logs":
            continue
        counts["log_calls"] += 1
        call = record["tool_calls"][event["call"] - 1]
        key = call["tool_call_id"]
        args = _arguments(requests[key])
        if args is None:
            continue
        message = responses[key]
        content = message["content"]
        if event["status"] in ("success", "no_data"):
            issue, content = tool_evidence.unpack(content, args, key, event["tool"])
            if issue or tool_evidence.result_problem(call, args, message=message):
                continue
        wrapped = message["content"].startswith((tool_evidence._ECHO, tool_evidence._META))
        if page := _page(event, args, content, counts, wrapped=wrapped):
            yield page


def _finding(code, window, *others, **evidence):
    return {
        "code": code,
        "action": "check",
        "service": window.service,
        "calls": [window.call, *(page.call for page in others)],
        "visible_from": max(p.visible for p in (window, *others)),
        "duration_ns": window.end - window.start,
        "evidence": evidence,
    }


def _checks(pages, counts):
    for page in pages:
        if page.start is None:
            continue
        duration = page.end - page.start
        same_second = page.start // NS == page.end // NS
        if duration < NS:
            bucket = "same_second" if same_second else "cross_second"
            counts[bucket + ("_success" if page.lines else "_empty")] += 1
        if page.lines:
            timed = [stamp for _, stamp in page.lines if stamp is not None]
            outside = sum(not page.start <= stamp < page.end for stamp in timed)
            counts["app_timed_lines"] += len(timed)
            counts["app_outside_lines"] += outside
            if len(timed) >= 3 and outside == len(page.lines):
                yield _finding("app_time_outside", page, app_timed_lines=outside)
            continue
        if not same_second or not page.total:
            continue
        # Prior observations can have different filters. They indicate activity, not
        # proof that the exact filter should have matched. Never use a parallel result.
        prior = [
            p
            for p in pages
            if p.scope == page.scope
            and p.visible <= page.turn
            and p.executed <= page.executed
            and p.inside(page)
        ]
        seen = {line for p in prior for line in p.inside(page)}
        if page.blocked_before_time:
            counts["same_second_blocked_before_time"] += 1
        else:
            yield _finding("same_second_empty", page, *prior, prior_distinct_lines=len(seen))
        # A real follow-up may have acquired different input. Preserve what it showed.
        for control in pages:
            if (
                control.start is None
                or control.turn < page.visible
                or control.executed < page.executed
                or control.signature != page.signature
                or not control.start <= page.start < page.end <= control.end
                or control.end - control.start <= duration
            ):
                continue
            hits = control.inside(page)
            if hits:
                yield _finding(
                    "wider_window_control",
                    page,
                    control,
                    distinct_lines=len(hits),
                    already_visible=len(hits & seen),
                    wider_duration_ns=control.end - control.start,
                )
                break


def audit(record):
    """Use original 1-based call coordinates. The counts describe the entire trace, never a prefix."""
    invalid = {"state": "abstain", "counts": {}, "findings": []}
    counts = Counter()
    try:
        events = observation_events(record)
        if not events:
            return invalid
        pages = sorted(_pages(record, events, counts), key=lambda p: (p.visible, p.turn, p.call))
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError, OverflowError):
        return invalid
    findings = sorted(_checks(pages, counts), key=lambda f: (f["visible_from"], f["calls"][0], f["code"]))
    return {"state": "ok", "counts": dict(counts), "findings": findings}


def visible_findings(audit_result, turn):
    """Only expose observations known at this assistant decision. Never include final totals."""
    if type(turn) is not int or turn < 1:
        raise ValueError("expected a positive assistant turn")
    return [f for f in audit_result["findings"] if f["visible_from"] <= turn]
