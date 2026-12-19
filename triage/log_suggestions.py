"""What can the actual pinned footer suggestion recover on the exact same input?

These are upper/lower bounds on counts, not a prediction about a later read.
No association is made from a result label when the optional hint is missing.
"""

from __future__ import annotations

from triage import (
    log_pages,
    log_preview,
    log_relaxation,
    log_stages,
    tool_evidence,
    turn_replay,
)


def _range(pair, total, limit):
    lo, hi = pair
    cap = total if limit is None else min(limit, total)
    if not hi:
        category = "none"
    elif hi < total:
        category = "below_total"
    elif cap < total:
        category = "display_limit"
    elif lo == total:
        category = "all"
    else:
        category = "uncertain"
    return {"eligible": [lo, hi], "shown": [min(lo, cap), min(hi, cap)], "category": category}


def assess(params, body):
    """Accept only the full empty page and the entire known optional postscript."""
    page = log_stages.parse_page(params, body)
    if not page or not (total := page["total"]):
        return None
    footer = log_preview.split_output(body.replace("\r\n", "\n"))[1]
    lines = [s for s in footer.splitlines() if s]
    hints = log_stages._hints(params, total)
    if lines[-len(hints) - 1 : -1] != hints or (
        page["window"] and not log_pages._time_bounds(params, footer, require_closed=True)
    ):
        return None
    if not page["include"] and not page["window"]:
        return None
    note = {k: page[k] for k in ("total", "matched", "excluded", "stage", "multiple_containers")}
    limit = params["limit"]
    note["limit"] = limit
    if page["window"]:
        note["clear_time"] = _range(page["bounds"]["without_window"], total, limit)
    if page["include"]:
        # The generic stage parser treats different predicates as independent.
        # Here, reject impossible counters and honor known literal implications.
        try:
            checks = log_relaxation.compare(
                params, total=total, matched=page["matched"], excluded=page["excluded"]
            )
        except ValueError:
            return None
        (removed,) = [p["eligible"] for p in checks["options"] if p["clear"] == ["filter"]]
        note["suggestion"] = "filter"
        note["clear_include"] = _range(removed, total, limit)
        note["clear_text"] = _range(checks["without_text"], total, limit)
    else:
        note["suggestion"] = "time"
    return note


def receipt(params, message):
    if message.get("name") != "fetch_pod_logs" or not tool_evidence.status_ok(message, "no_data"):
        return None
    state, body = turn_replay.visible_body(params, message, "fetch_pod_logs")
    return assess(params, body) if state == "verified" else None
