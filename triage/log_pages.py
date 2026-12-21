"""Validate the visible query and page before using it to correct a log claim."""

from __future__ import annotations

import json
import re

from triage.frontend_events import BOUTIQUE_POD_FIELDS, frontend_source
from triage.frontend_failures import visible_log_pages
from triage.holmes_io import evidence_history, parse_object
from triage.log_preview import clipped
from triage.log_time import NS, timestamp_ns
from triage.tool_evidence import envelope as _envelope
from triage.tool_evidence import result_problem
from triage.trajectory import _current_app, _integer, observation_events

_COUNT = r"([1-9][0-9]{0,11}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})"
_TOTAL = re.compile(rf"Total logs found before filtering: {_COUNT}")
_DISPLAY = re.compile(
    rf"Display: Showing (?:all {_COUNT} (?:filtered )?logs|"
    rf"latest {_COUNT} of {_COUNT} (?:filtered )?logs \({_COUNT} omitted\))"
)


def _counts(args, body, footer):
    # visible_log_pages has already matched the namespace and Pod. A missing
    # or clipped footer is different from a well-formed page with omitted rows.
    meta = footer.splitlines()
    containers = [s for s in meta if s.lower().startswith("- container")]
    sources = [s for s in meta if s.lower().startswith("- log source")]
    totals = [s for s in meta if s.startswith("Total logs found before filtering:")]
    displays = [s for s in meta if s.startswith("Display:")]
    if (
        not _current_app(args)
        or any(args.get(k) is not None and not isinstance(args[k], str) for k in ("filter", "exclude_filter"))
        or containers not in ([], ["- Container: server"], ["- Container Name: server"])
        or sources not in ([], ["- Log source: Current and previous container logs"])
        or len(totals) != 1
        or len(displays) != 1
        or not (total := _TOTAL.fullmatch(totals[0]))
        or not (display := _DISPLAY.fullmatch(displays[0]))
    ):
        return None
    shown, available, omitted, before = (
        int(v.replace(",", ""))
        for v in (display[1] or display[2], display[3] or display[1], display[4] or "0", total[1])
    )
    if (
        not body
        or clipped(body)
        or body.splitlines() != body.replace("\r\n", "\n").split("\n")
        or shown != len(body.splitlines())
        or shown + omitted != available
        or available > before
        or (args.get("limit") is not None and shown > int(args["limit"]))
    ):
        return None
    return before, shown, available, omitted


def _source(footer, params):
    """An additional, noncanonical declaration must not override the expected one."""
    expected = {
        f"- Pod: {params['pod_name']}",
        f"- Namespace: {params['namespace']}",
        "- Container: server",
        "- Container Name: server",
        "- Log source: Current and previous container logs",
    }
    for line in footer.splitlines():
        if line not in expected and re.match(
            r"^\s*[-*]?\s*(?:pods?|namespaces?|containers?|log\s*source)\b", line, re.IGNORECASE
        ):
            return False
    return True


def reviewed_events(record, trace, params, *, conflicts=None, allow_abstain=False):
    """Recompute page identities and visibility. Only source diagnostics may outlive a malformed report."""
    if trace.get("state") not in ("review", "no_flags") and not (allow_abstain and trace.get("state") == "abstain"):
        return None
    events = observation_events(record, log_args=params, conflicts=conflicts)
    reported = trace.get("events")
    if not events or not isinstance(reported, list) or len(events) != len(reported):
        return None
    # The finished review can add follow-up annotations to earlier calls.
    fields = ("call", "turn", "visible_from", "tool", "status", "service", "target")
    for event, saved in zip(events, reported, strict=True):
        if not isinstance(saved, dict) or any(
            type(event.get(k)) is not type(saved.get(k)) or event.get(k) != saved.get(k) for k in fields
        ):
            return None
    messages = evidence_history(record) or []
    turns = sum(m.get("role") == "assistant" for m in messages if isinstance(m, dict))
    if type(trace.get("turns")) is not int or trace["turns"] != turns:
        return None
    return events


def _paired_relative(params):
    """A supplied negative bound is relative to the other bound, if present."""
    values = params.get("start_time"), params.get("end_time")
    return all(v not in (None, "") for v in values) and any(_integer(v, -86400, 0) is not None for v in values)


def _paired_bounds(params, bounds, when):
    """Mirror the pinned process_timestamps_to_int for two supplied window parameters."""
    left, right = params["start_time"], params["end_time"]
    # The pinned model converts integer starts to strings, but not integer ends.
    if type(left) is int:
        left = str(left)
    if not isinstance(left, str) or not isinstance(right, str):
        return None
    first, second = (_integer(v, -86400, 0) for v in (left, right))
    if first == 0 or second == 0:
        return None
    if first is not None and second is not None:
        # A trailing duration is the offset of the end from execution. A
        # leading duration is the lookback from that end, not from execution.
        if not when or when[0] % NS:
            return None
        end, duration = when[0] + second * NS, -first * NS
    else:
        # With a negative end, the supplied absolute start becomes the end.
        end, duration = (bounds[1], -first * NS) if first is not None else (bounds[0], -second * NS)
    # Avoid interpreting subsecond inputs as a known precision mode.
    if end % NS or end <= duration:
        return None
    return end - duration, end, duration


def _time_bounds(params, footer, require_closed):
    """Decline on a clock conflict, without interpreting the application clock as a container clock."""
    when = []
    windows = []
    for line in footer.splitlines():
        if re.match(r"^\s*[-*]?\s*Query executed at\b", line, re.IGNORECASE):
            match = re.fullmatch(r"- Query executed at: (\S+) \(UTC\)", line)
            if not match or (stamp := timestamp_ns(match[1])) is None or not match[1].endswith(("Z", "+00:00")):
                return None
            when.append(stamp)
        if re.match(r"^\s*[-*]?\s*Log time range\b", line, re.IGNORECASE):
            match = re.fullmatch(r"- Log time range: (\S+) \(UTC\) to (\S+) \(UTC\)(?: \(.*\))?", line)
            if not match:
                return None
            windows.append(match.groups())
    if len(when) > 1 or len(windows) > 1:
        return None
    paired_request = _paired_relative(params)
    span = None
    bounds = []
    for i, key in enumerate(("start_time", "end_time")):
        raw = params.get(key)
        echo = windows[0][i] if windows else None
        if raw in (None, ""):
            if echo is not None and not (i and echo == "now"):
                return None
            bounds.append(when[0] if i and when else None)
        elif (seconds := _integer(raw, -86400, 0)) is not None:
            if echo is not None and str(raw) != echo:
                return None
            bounds.append(when[0] + seconds * NS if when else None)
        else:
            stamp = timestamp_ns(raw)
            # The tool can print the submitted offset unchanged under a fixed UTC label.
            if stamp is None or (echo is not None and not (
                (paired_request and echo == raw)
                or (echo.endswith(("Z", "+00:00")) and timestamp_ns(echo) == stamp)
            )):
                return None
            bounds.append(stamp)
    start, end = bounds
    if paired_request:
        if not (paired := _paired_bounds(params, bounds, when)):
            return None
        start, end, span = paired
    if start is not None and end is not None and start >= end:
        return None
    if when and end is not None and end > when[0]:
        if require_closed:
            return None
        # A query extending into the future can still provide individual
        # earlier events. Do not assume coverage of the requested interval.
        end = when[0]
        if paired_request and start >= end:
            return None
    return start, end, span


def times_fit(params, footer, first, last, *, require_closed=True):
    """Check both inclusive edges and the length of a paired lookback."""
    if not (window := _time_bounds(params, footer, require_closed)):
        return False
    start, end, span = window
    return (
        (start is None or first >= start)
        and (end is None or last <= end)
        and (span is None or last - first <= span)
    )


def visible_times(params, footer, stamps):
    """Select positive clock candidates only. Never infer complete coverage of the page."""
    if not (window := _time_bounds(params, footer, False)):
        return set()
    start, end, span = window
    kept = {t for t in stamps if (start is None or t >= start) and (end is None or t <= end)}
    if kept and span is not None and max(kept) - min(kept) > span:
        return set()
    return kept


def _frontend_scope(body, params, footer=""):
    # A container timestamp and an application timestamp need not coincide.
    # Decline to rewrite an exclusion on a conflict. We cannot anchor a relative
    # request to an absolute application timestamp without the query clock.
    bounds = []
    for name in ("start_time", "end_time"):
        value = params.get(name)
        if value in (None, "") or _integer(value, -86400, 0) is not None:
            bounds.append(None)
        elif (bound := timestamp_ns(value)) is not None:
            bounds.append(bound)
        else:
            return False
    start, end = bounds
    if _paired_relative(params):
        if not (window := _time_bounds(params, footer, require_closed=False)):
            return False
        start, end = window[:2]
    if start is not None and end is not None and start >= end:
        return False
    pod = params["pod_name"]
    for line in body.splitlines():
        text = line.removeprefix(f"{pod}/server: ")
        if not text.lstrip().startswith("{"):
            continue
        try:
            row = parse_object(text)
        except (ValueError, RecursionError):
            continue
        if row.get("message") not in ("request complete", "request error"):
            continue
        if not frontend_source(row, namespace=params["namespace"]) or any(
            row.get(key, pod) != pod for key in BOUTIQUE_POD_FIELDS
        ):
            return False
        if start is None and end is None:
            continue
        when = timestamp_ns(row.get("timestamp"))
        if when is None or (start is not None and when < start) or (end is not None and when > end):
            return False
    return True


def linked_output(tool, params, reply, payload, tool_name):
    return (
        not result_problem(tool, params)
        and _envelope(reply, payload, params, tool["tool_call_id"], tool_name)
    )


def archived_output(tool, body, footer, params):
    """For edits based on cross-page evidence require the saved payload as well as the visible message."""
    result = tool["result"]
    if result_problem(tool, params):
        return False
    try:
        return result.get("data") == body + footer and json.dumps(
            result.get("params", params), sort_keys=True, allow_nan=False
        ) == json.dumps(params, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return False


def _matches(tool, params, reply, body, footer):
    return _source(footer, params) and linked_output(tool, params, reply, body + footer, "fetch_pod_logs")


def failure_linked(tool, params, reply, body, footer):
    """A linked reply may still be unsuitable as a positive observation."""
    return (not footer or _counts(params, body, footer) is not None) and _matches(
        tool, params, reply, body, footer
    )


def failure_source(tool, params, reply, body, footer):
    """Older bare frontend pages can supply individual facts, never coverage counts."""
    return failure_linked(tool, params, reply, body, footer) and _frontend_scope(body, params, footer)


def _page_inputs(record, events, arguments, services):
    messages = evidence_history(record) or []
    replies = {
        m["tool_call_id"]: m["content"] for m in messages if isinstance(m, dict) and m.get("role") == "tool"
    }
    for event, body, footer in visible_log_pages(record, events, services):
        call = event["call"]
        tool = record["tool_calls"][call - 1]
        yield event, body, footer, tool, arguments[call], replies[tool["tool_call_id"]]


def linked_pages(record, events, arguments, services):
    """An authenticated reply may veto a request even when its scope disallows positive evidence."""
    for event, body, footer, tool, params, reply in _page_inputs(record, events, arguments, services):
        if (counts := _counts(params, body, footer)) and _matches(tool, params, reply, body, footer):
            in_scope = event["service"] != "frontend" or _frontend_scope(body, params, footer)
            yield event, body, footer, counts, in_scope


def validated_pages(record, events, arguments, services):
    """Return the same trusted pages for partial-coverage and positive-evidence checks."""
    for event, body, footer, counts, in_scope in linked_pages(record, events, arguments, services):
        if in_scope:
            yield event, body, footer, counts


def mixed_server_lines(record, events, arguments, services):
    """Separate clock-index candidates only. Do not extend single-container evidence rules."""
    declaration = "- Container(s): Multiple containers"
    for event, body, footer, tool, params, reply in _page_inputs(record, events, arguments, services):
        if any(params.get(k) for k in ("container", "container_name")):
            continue
        lines = footer.splitlines()
        if [line for line in lines if line.lower().startswith("- container")] != [declaration]:
            continue
        # Keep the original multi-container declaration when verifying the actual reply.
        remaining = "\n".join(line for line in lines if line != declaration)
        if (
            not (counts := _counts(params, body, remaining))
            or not _source(remaining, params)
            or not linked_output(tool, params, reply, body + footer, "fetch_pod_logs")
        ):
            continue
        prefix = f"{params['pod_name']}/server: "
        marked = [(i, s[len(prefix):]) for i, s in enumerate(body.splitlines(), 1) if s.startswith(prefix)]
        if marked:
            yield event, marked, footer, counts
