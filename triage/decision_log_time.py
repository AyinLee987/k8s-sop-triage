"""Recognise literal null time bounds independently of the data being searched.

The field's format follows the tool contract across pods. Nothing here
asserts that the requests share a time window, data source or intent.
"""

from __future__ import annotations

import re

from triage import (
    log_stages,
    log_time,
    query_review,
    tool_coach,
    tool_evidence,
    tool_retry_context,
)

_TOOL = "fetch_pod_logs"
_ERROR = "Error fetching logs: Unknown string format: null"
_FIELDS = ("start_time", "end_time")


def _fields(req):
    fn = req["function"]
    if fn["name"] != _TOOL:
        return ()
    params = query_review._object(fn["arguments"])
    if not params or not any(params.get(k) == "null" for k in _FIELDS):
        return ()
    return tuple(k for k in _FIELDS if params.get(k) == "null")


def _expanded(params):
    # The pinned PodLoggingTool reads these five keys with dict.get. Its Kubernetes
    # error result serializes all five. Never mutate the request or infer the source.
    return {**dict.fromkeys((*_FIELDS, "filter", "exclude_filter", "limit")), **params}


def _supported(req):
    if not tool_retry_context._plain(req, {}):
        return False
    sent = query_review._object(req["function"]["arguments"])
    if not sent or not log_stages._request_service(params := _expanded(sent)):
        return False
    for key in _FIELDS:
        v = params[key]
        if v is None or v == "null" or log_time.timestamp_ns(v) is not None:
            continue
        if key != "start_time" or not re.fullmatch(r"-[1-9][0-9]{0,8}", v):
            return False
    return True


def _matches(req, reply):
    if (
        not _supported(req)
        or reply.get("name") != _TOOL
        or not tool_retry_context._plain(req, reply)
        or not tool_evidence.agrees_with_error(reply, _ERROR)
    ):
        return False
    params = query_review._object(req["function"]["arguments"])

    # Only the unmodified request or the complete pinned expansion is evidence.
    # A partially added key cannot turn a conflicting peer into a witness.
    def check(expected):
        return tool_evidence.unpack(
            reply.get("content"), expected, req["id"], _TOOL, require_echo=True, exact_echo=True
        )

    issue, body = check(params)
    if issue == "echo_parameters" and (expanded := _expanded(params)).keys() != params.keys():
        issue, body = check(expanded)
    return not issue and body == _ERROR + ":\n\n"


def checks(history, turn, drafts):
    """Keep simultaneous receipts together. Never assert a client status from visible text."""
    pending = [(n, fields) for n, req in drafts if (fields := _fields(req)) and _supported(req)]
    prior = {}
    for pos, req, reply in tool_coach._arrivals(history, latest_only=not pending):
        fields = _fields(req)
        if not fields:
            continue
        match = _matches(req, reply)
        if match and pos["visible_from"] == turn:
            yield {"stage": "reply", **pos, "fields": list(fields), "state": "matching_text"}
        # The diagnostic names the bad text but not the field. A request
        # containing two literal bounds cannot anchor a field-specific repeat.
        for key in fields:
            prior.setdefault(key, []).append((pos, match and len(fields) == 1))
    for n, fields in pending:
        row = {"turn": turn, "issued": n, "kind": "literal_log_time", "fields": list(fields), "prior": []}
        if len(fields) == 1 and (peers := prior.get(fields[0])):
            latest = max(pos["visible_from"] for pos, _ in peers)
            controls = [(pos, ok) for pos, ok in peers if pos["visible_from"] == latest]
            if all(ok for _, ok in controls):
                row.update(prior=[p["issued"] for p, _ in controls], prior_visible_from=latest)
        yield {"stage": "draft", **row}


def actions(records):
    return [{k: v for k, v in r.items() if k != "stage"} for r in records if r["stage"] == "draft"]
