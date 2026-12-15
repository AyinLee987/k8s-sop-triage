"""Validate the visible query and page before using it to correct a log claim."""

from __future__ import annotations

import json
import re

from triage.frontend_failures import visible_log_pages
from triage.holmes_io import parse_object, reported_error
from triage.log_time import NS, timestamp_ns
from triage.trajectory import _current_app, _integer, observation_events

_COUNT = r"([1-9][0-9]{0,11}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})"
_TOTAL = re.compile(rf"Total logs found before filtering: {_COUNT}")
_DISPLAY = re.compile(
    rf"Display: Showing (?:all {_COUNT} (?:filtered )?logs|"
    rf"latest {_COUNT} of {_COUNT} (?:filtered )?logs \({_COUNT} omitted\))"
)


def _envelope(text, payload, params, cid, tool_name):
    """Do not extract facts from parameter echoes or arbitrary prose before a JSON line."""
    if text.strip() == payload:
        return True
    echo = "Params used for the tool call: "
    end = ". The tool call output follows on the next line.\n"
    meta = "tool_call_metadata="
    text = text.replace("\r\n", "\n")
    try:
        if text.startswith(echo):
            _, stop = json.JSONDecoder().raw_decode(text, len(echo))
            supplied = parse_object(text[len(echo) : stop])
            if tool_name == "kubernetes_tabular_query":
                # Holmes drops null optional selectors from the rendered parameter echo.
                params = {
                    key: value
                    for key, value in params.items()
                    if key in supplied
                    or value is not None
                    or key not in ("field_selector", "filter_pattern", "label_selector")
                }
            if json.dumps(supplied, sort_keys=True, allow_nan=False) != json.dumps(
                params, sort_keys=True, allow_nan=False
            ) or not text.startswith(end, stop):
                return False
            text = text[stop + len(end) :]
        if not text.startswith(meta):
            return False
        _, stop = json.JSONDecoder().raw_decode(text, len(meta))
        return parse_object(text[len(meta) : stop]) == {
            "tool_name": tool_name,
            "tool_call_id": cid,
        } and text[stop:].strip() == payload.replace("\r\n", "\n")
    except (ValueError, RecursionError):
        return False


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


def reviewed_events(record, trace, params):
    """Recompute page identities and their visibility before citing a completed trace."""
    if trace.get("state") not in ("review", "no_flags"):
        return None
    events = observation_events(record, log_args=params)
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
    messages = record.get("messages") or record.get("conversation_history") or []
    turns = sum(m.get("role") == "assistant" for m in messages if isinstance(m, dict))
    if type(trace.get("turns")) is not int or trace["turns"] != turns:
        return None
    return events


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
    relative_start = _integer(params.get("start_time"), -86400, 0)
    relative_end = _integer(params.get("end_time"), -86400, 0)
    span = None
    if relative_start is not None and relative_end is not None:
        span = (relative_end - relative_start) * NS
        if span <= 0:
            return None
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
            if stamp is None or (
                echo is not None and (not echo.endswith(("Z", "+00:00")) or timestamp_ns(echo) != stamp)
            ):
                return None
            bounds.append(stamp)
    start, end = bounds
    if start is not None and end is not None and start >= end:
        return None
    if when and end is not None and end > when[0]:
        if require_closed:
            return None
        # A query extending into the future can still provide individual
        # earlier events. Do not assume coverage of the requested interval.
        end = when[0]
    return start, end, span


def times_fit(params, footer, first, last, *, require_closed=True):
    """Check both edges and, even without an absolute anchor, the relative window length."""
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


def _frontend_scope(body, params):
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
        for key, value in (
            ("pod", pod),
            ("pod_name", pod),
            ("namespace", params["namespace"]),
            ("container", "server"),
            ("container_name", "server"),
        ):
            if row.get(key, value) != value:
                return False
        if start is None and end is None:
            continue
        when = timestamp_ns(row.get("timestamp"))
        if when is None or (start is not None and when < start) or (end is not None and when > end):
            return False
    return True


def linked_output(tool, params, reply, payload, tool_name):
    return (
        not reported_error(tool.get("error"))
        and not reported_error(tool["result"].get("error"))
        and _envelope(reply, payload, params, tool["tool_call_id"], tool_name)
    )


def archived_output(tool, body, footer, params):
    """For edits based on cross-page evidence require the saved payload as well as the visible message."""
    result = tool["result"]
    for entry in (tool, result):
        code = entry.get("return_code")
        if reported_error(entry.get("error")) or (code is not None and (type(code) is not int or code != 0)):
            return False
    try:
        return result.get("data") == body + footer and json.dumps(
            result.get("params", params), sort_keys=True, allow_nan=False
        ) == json.dumps(params, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return False


def _matches(tool, params, reply, body, footer):
    return _source(footer, params) and linked_output(tool, params, reply, body + footer, "fetch_pod_logs")


def failure_source(tool, params, reply, body, footer):
    """Older bare frontend pages can supply individual facts, never coverage counts."""
    return (
        (not footer or _counts(params, body, footer) is not None)
        and _matches(tool, params, reply, body, footer)
        and _frontend_scope(body, params)
    )


def _page_inputs(record, events, arguments, services):
    messages = record.get("messages") or record.get("conversation_history") or []
    replies = {
        m["tool_call_id"]: m["content"] for m in messages if isinstance(m, dict) and m.get("role") == "tool"
    }
    for event, body, footer in visible_log_pages(record, events, services):
        call = event["call"]
        tool = record["tool_calls"][call - 1]
        yield event, body, footer, tool, arguments[call], replies[tool["tool_call_id"]]


def validated_pages(record, events, arguments, services):
    """Return the same trusted pages for partial-coverage and positive-evidence checks."""
    for event, body, footer, tool, params, reply in _page_inputs(record, events, arguments, services):
        if (
            not (counts := _counts(params, body, footer))
            or not _matches(tool, params, reply, body, footer)
            or (event["service"] == "frontend" and not _frontend_scope(body, params))
        ):
            continue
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
