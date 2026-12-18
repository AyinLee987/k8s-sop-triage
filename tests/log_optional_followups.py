"""Compare optional previews with later, independently issued log queries.

All previews use a moving lookback. Even identical time arguments or equal
durations cannot identify the original instant, Pod instance or available rows.
Only anonymous dispatch coordinates, status categories and counts leave this file.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_optional_previews as previews

from triage import (
    holmes_io,
    log_arguments,
    log_funnel,
    log_pages,
    log_preview,
    log_retry_bounds,
    log_stages,
    log_time,
    query_review,
    tool_coach,
    trajectory,
)

audit = previews.audit
_ENDPOINTS = ("start_time", "end_time")
_FILTERS = ("filter", "exclude_filter")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent log follow-up")


def _literal(pattern):
    if not pattern:
        return True
    words = log_retry_bounds._literals(pattern)
    return words and all(
        word.strip() and word.strip() not in log_arguments._PLACEHOLDERS
        for word in words
    )


def _fixed(preview, sent, call, status):
    """Compare declared intervals only after checking the saved and displayed page."""
    start, end = (log_time.timestamp_ns(sent.get(k)) for k in _ENDPOINTS)
    if start is None or end is None or start >= end:
        return []
    flags = ["absolute"]
    text = call["result"]["data"]
    body, footer = log_preview.split_output(text)
    counts = (
        log_stages.parse_page(sent, text)
        if status == "no_data"
        else log_funnel.visible_totals(sent, text)
    )
    if not counts or not log_pages.archived_output(call, body, footer, sent):
        return flags + ["unchecked_page"]
    if not log_pages._time_bounds(sent, footer, require_closed=True):
        return flags + ["unclosed"]
    flags.append("closed")
    if counts["multiple_containers"]:
        return flags + ["multiple_containers"]
    if not log_pages._source(footer, sent):
        return flags + ["unchecked_page"]
    flags.append("single_source")
    if not all(_literal(sent[k]) for k in _FILTERS):
        return flags + ["ambiguous_filter"]
    flags.append("qualified")
    # Equality here is on the wire. No archived expression is executed.
    same_filters = all(sent[k] == preview[k] for k in _FILTERS)
    same_limit = sent["limit"] == preview["limit"]
    duration = end - start == -int(preview["start_time"]) * log_time.NS
    displayed = status == "no_data" or counts["shown"] == counts["available"]
    unfiltered = not any(sent[k] for k in _FILTERS)
    checks = {
        "same_duration": duration,
        "same_filters": same_filters,
        "same_limit": same_limit,
        "same_filters_limit": same_filters and same_limit,
        "same_duration_filters": duration and same_filters,
        "same_duration_filters_limit": duration and same_filters and same_limit,
        "no_display_omissions": displayed,
        "unfiltered_nonempty_display": unfiltered and displayed and status == "success",
    }
    return flags + [name for name, ok in checks.items() if ok]


def _trace(messages, calls):
    # Materialize *all* prefix choices before inspecting any archived results.
    pending = list(previews._freeze(messages))
    receipts = {row["issued"]: row for row in audit._trace(messages, calls)}
    _require(all(row["evidence"] != "unverified" for row in receipts.values()))
    turns = sum(m["role"] == "assistant" for m in messages)
    saved = {call["tool_call_id"]: call for call in calls}
    logs = {}
    for pos, request, _ in tool_coach._arrivals(messages, latest_only=False):
        if request["function"]["name"] == "fetch_pod_logs":
            n = pos["issued"]
            _require(receipts[n]["turn"] == pos["turn"])
            logs[n] = (pos, request, saved[request["id"]])
    _require(logs.keys() == receipts.keys())
    for row, original, changed in pending:
        n = row["issued"]
        pos, request, _ = logs[n]
        receipt = receipts[n]
        expected = "time" if row["choice"] == "open_end" else "invalid_arguments"
        _require(
            original == request["function"]["arguments"]
            and pos["turn"] == row["turn"]
            and receipt["issue"] == expected
            and receipt["static_action"] == "verify"
            and receipt["static"] == "match"
        )
        if row["state"] != "ready":
            continue
        preview = holmes_io.parse_object(changed)
        _require(
            log_stages._scope(preview)
            and preview["end_time"] is None
            and preview["start_time"].startswith("-")
        )
        source = trajectory._log_source(preview)
        _require(isinstance(source, str) and source)
        later = 0
        pairs = []
        for k, (at, req, call) in logs.items():
            if at["turn"] < pos["visible_from"] or at["visible_from"] > turns:
                continue
            later += 1
            sent = query_review._object(req["function"]["arguments"])
            if not sent or any(
                sent.get(f) != preview[f] for f in ("namespace", "pod_name")
            ):
                continue
            outcome = receipts[k]
            flags = ["same_target"]
            identical = holmes_io._same_json(sent, preview)
            if identical:
                flags.append("identical_request")
            if trajectory._log_source(sent) == source:
                flags.append("same_source")
                if outcome["evidence"] == "strict" and outcome["issue"] in (
                    "success",
                    "no_data",
                ):
                    flags.append("verified")
                    if identical:
                        flags.append("same_parameters")
                    if all(f in sent and sent[f] == preview[f] for f in _ENDPOINTS):
                        flags.append("same_time_arguments")
                    flags.extend(_fixed(preview, sent, call, outcome["issue"]))
            pairs.append({**at, "status": outcome["issue"], "checks": flags})
        yield {**pos, "choice": row["choice"], "later_logs": later, "pairs": pairs}


def _summary(rows):
    """Count distinct previews separately from pairs. One preview may have many later reads."""
    result = {
        "later_logs": {
            "requests": sum(bool(r["later_logs"]) for r in rows),
            "pairs": sum(r["later_logs"] for r in rows),
        }
    }
    for check in (
        "same_target",
        "identical_request",
        "same_source",
        "verified",
        "same_parameters",
        "same_time_arguments",
        "absolute",
        "unchecked_page",
        "unclosed",
        "closed",
        "multiple_containers",
        "single_source",
        "ambiguous_filter",
        "qualified",
        "same_duration",
        "same_filters",
        "same_limit",
        "same_filters_limit",
        "same_duration_filters",
        "same_duration_filters_limit",
        "no_display_omissions",
        "unfiltered_nonempty_display",
    ):
        hits = [
            [p["status"] for p in row["pairs"] if check in p["checks"]] for row in rows
        ]
        result[check] = {
            "requests": sum(bool(h) for h in hits),
            "pairs": sum(map(len, hits)),
            "statuses": dict(Counter(s for h in hits for s in h)),
        }
    return result


def run():
    groups = {
        "pilots": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    rows, traces = [], {}
    for name, records in groups.items():
        for number, (messages, calls) in enumerate(records, 1):
            traces[name] = number
            rows.extend(
                {"source": name, "trace": number, **r} for r in _trace(messages, calls)
            )
    _require(traces == {"pilots": 38, "learning_and_incident": 25})
    _require(
        Counter(r["choice"] for r in rows) == {"open_end": 25, "lookback_filter": 2}
    )
    return {
        "version": 1,
        "dispatched": 0,
        "traces": traces,
        "requests": rows,
        "summary": _summary(rows),
        "by_choice": {
            choice: _summary([r for r in rows if r["choice"] == choice])
            for choice in ("open_end", "lookback_filter")
        },
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, *audit.pilots._INVALID):
        sys.exit("Could not verify the follow-up evidence.")
