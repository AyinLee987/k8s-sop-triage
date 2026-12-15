"""Validate the visible query and page before using it to correct a log claim."""

from __future__ import annotations

import json
import re

from triage.frontend_failures import visible_log_pages
from triage.holmes_io import parse_object, reported_error
from triage.log_window import _ns
from triage.trajectory import _current_app, _integer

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


def _frontend_scope(body, params):
    # A container timestamp and an application timestamp need not coincide.
    # Decline to rewrite an exclusion on a conflict. We cannot anchor a relative
    # request to an absolute application timestamp without the query clock.
    bounds = []
    for name in ("start_time", "end_time"):
        value = params.get(name)
        if value in (None, "") or _integer(value, -86400, 0) is not None:
            bounds.append(None)
        elif (bound := _ns(value)) is not None:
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
        when = _ns(row.get("timestamp"))
        if when is None or (start is not None and when < start) or (end is not None and when > end):
            return False
    return True


def linked_output(tool, params, reply, payload, tool_name):
    return (
        not reported_error(tool.get("error"))
        and not reported_error(tool["result"].get("error"))
        and _envelope(reply, payload, params, tool["tool_call_id"], tool_name)
    )


def _matches(tool, params, reply, body, footer):
    return _source(footer, params) and linked_output(tool, params, reply, body + footer, "fetch_pod_logs")


def failure_source(tool, params, reply, body, footer):
    """Older bare frontend pages can supply individual facts, never coverage counts."""
    return (
        (not footer or _counts(params, body, footer) is not None)
        and _matches(tool, params, reply, body, footer)
        and _frontend_scope(body, params)
    )


def validated_pages(record, events, arguments, services):
    """Return the same trusted pages for partial-coverage and positive-evidence checks."""
    messages = record.get("messages") or record.get("conversation_history") or []
    replies = {
        m["tool_call_id"]: m["content"] for m in messages if isinstance(m, dict) and m.get("role") == "tool"
    }
    for event, body, footer in visible_log_pages(record, events, services):
        call = event["call"]
        tool = record["tool_calls"][call - 1]
        cid, params = tool["tool_call_id"], arguments[call]
        if (
            not (counts := _counts(params, body, footer))
            or not _matches(tool, params, replies[cid], body, footer)
            or (event["service"] == "frontend" and not _frontend_scope(body, params))
        ):
            continue
        yield event, body, footer, counts
