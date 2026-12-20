"""Conditional repairs of frontend completion visibility on one immutable, already read page input."""

from __future__ import annotations

import re

from triage import (
    cart_write_filter,
    frontend_events,
    holmes_io,
    log_control,
    log_filter_counts,
    log_severity,
    log_stages,
    log_window_delta,
)

FIELDS, CLEAR, OUTWARD, RAISE = 1, 2, 4, 8
ALLOWED = ((FIELDS, "fields"), (CLEAR, "clear"), (OUTWARD, "outward"), (RAISE, "limit120"))
_PATTERN = re.compile(cart_write_filter.COMPLETIONS, re.IGNORECASE)


def _require(ok):
    if not ok:
        raise ValueError("unverified cart completion selection")


def _recognized(text):
    """Count occurrences, not distinct requests. Never trust a match within nested text."""
    if not text.lstrip().startswith("{") or log_severity._too_deep(text):
        return False
    try:
        row = holmes_io.parse_object(text)
    except (ValueError, RecursionError, ArithmeticError):
        return False
    status, elapsed = row.get("http.resp.status"), row.get("http.resp.took_ms")
    return (
        frontend_events.app_source(row)
        and row.get("message") == "request complete"
        and row.get("http.req.method") == "POST"
        and row.get("http.req.path") == "/cart"
        and type(status) is int
        and 100 <= status <= 599
        and type(elapsed) is int
        and elapsed >= 0
    )


def _table(logs, params, window, result):
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    desired = log_window_delta.requested(params)
    _require(desired and window in (desired, tuple(t // 1000 * 1000 for t in desired)))
    _require(
        log_stages._scope(params) == "frontend"
        and log_control._identified(params["namespace"], params["pod_name"], "frontend")
    )
    _require(len(logs) <= log_severity._MAX_ROWS and len({id(row) for row in logs}) == len(logs))
    # Only change the time when the tool really truncated a requested tail.
    outer = window[0], ((desired[1] + 999) // 1000) * 1000
    template = params["filter"] == cart_write_filter.COMPLETIONS
    include = _PATTERN if template else log_filter_counts._matcher(params["filter"])
    exclude = log_filter_counts._matcher(params["exclude_filter"])
    limit = params["limit"]
    allowed = (
        (0 if template else FIELDS)
        | (CLEAR if exclude else 0)
        | (OUTWARD if window[1] < desired[1] else 0)
        | (RAISE if limit and limit < 120 else 0)
    )
    targets = set()
    rows = []
    chars = last = miss = drop = 0
    for i, row in enumerate(logs):
        t, text = row.timestamp_ms, row.content
        _require(
            type(t) is int
            and t > 0
            and last <= t
            and type(text) is str
            and 0 < len(text) <= log_severity._MAX_LINE
        )
        last = t
        chars += len(text)
        _require(chars <= log_severity._MAX_CHARS and text.splitlines() == [text])
        current = not include or bool(include.search(text))
        rejected = bool(exclude and exclude.search(text))
        miss += int(not current)
        drop += int(current and rejected)
        if desired[0] <= t <= desired[1] and _recognized(text):
            targets.add(i)
        if not outer[0] <= t <= outer[1]:
            continue
        # Template matching can remove *and* add rows. Retain every matching
        # non-target for tail competition, including rows outside the intent.
        field_hit = bool(_PATTERN.search(text))
        if current or field_hit:
            needed = (
                (0 if current else FIELDS) | (CLEAR if rejected else 0) | (OUTWARD if t > window[1] else 0)
            )
            forbidden = 0 if field_hit else FIELDS
            rows.append((i, needed, forbidden))
    _require((miss, drop) == (removed, excluded))
    selections = {}
    for mask in range(16):
        if mask & ~allowed:
            continue
        eligible = [i for i, needed, forbidden in rows if needed & mask == needed and not forbidden & mask]
        cap = 120 if mask & RAISE else limit
        suffix = eligible[-cap:] if cap else eligible
        if not mask:
            _require(len(eligible) == available and len(shown) == len(suffix))
            _require(all(logs[i] is item for i, item in zip(suffix, shown, strict=True)))
        selections[mask] = suffix
    return targets, selections


def _summary(targets, selections):
    baseline = set(selections[0])
    plans = []
    if not targets:
        state = "unobserved"
    elif targets <= baseline:
        state = "covered"
    else:
        successful = [k for k, v in selections.items() if targets.issubset(v)]
        state = "recoverable" if successful else "insufficient"
        for mask in sorted(successful, key=lambda m: (m.bit_count(), m)):
            if any(other != mask and other & mask == other for other in successful):
                continue
            after = set(selections[mask])
            plans.append(
                {
                    "changes": [label for bit, label in ALLOWED if bit & mask],
                    "shown": len(after),
                    "other_lost": len(baseline - after),
                    "other_added": len(after - baseline - targets),
                }
            )
    return {"state": state, "recognized": len(targets), "visible": len(targets & baseline), "plans": plans}


def analyze(logs, params, window, result):
    """Caller supplies the known original input and validated source. Return aggregates only."""
    return _summary(*_table(logs, params, window, result))
