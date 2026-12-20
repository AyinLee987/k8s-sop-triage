"""Private row counts for one Holmes filter invocation. No history, log text or identifiers in output."""

from __future__ import annotations

import re
from itertools import combinations

from triage import log_retry_bounds, log_stages


def _require(ok):
    if not ok:
        raise ValueError("inconsistent log filter observation")


def _previous_failed(reads, total, *, combine=False):
    """Validate both readers. Nonzero --previous exits cannot prove absence."""
    _require(len(reads) == 2 and all(type(flag) is bool and src for flag, src in reads))
    sources = dict(reads)
    _require(sources.keys() == {True, False})
    for previous, (status, count, multi, code) in sources.items():
        _require(type(count) is int and count >= 0 and multi is False and type(code) is int)
        _require(
            (status == "read" and code == 0) or (previous and status == "failed" and count == 0 and code != 0)
        )
    _require(combine or sources[True][1] == 0)
    _require(sources[True][1] + sources[False][1] == total)
    return sources[True][0] == "failed"


def _matcher(value):
    if not value:
        return None
    # Only nonempty, bounded literal alternatives. Never compile an arbitrary expression.
    _require(log_retry_bounds._literals(value) is not None)
    return re.compile(value, re.IGNORECASE)


def _clock(stamp, window):
    _require(stamp is None or type(stamp) is int)
    if window is None:
        return "unbounded"
    # In the pinned implementation both zero and None bypass the time check.
    if not stamp:
        return "bypassed"
    return "inside" if window[0] <= stamp <= window[1] else "outside"


def _inputs(logs, params, window, result):
    _require(type(logs) is list and log_stages._scope(params))
    if params["start_time"] or params["end_time"]:
        _require(
            type(window) is tuple
            and len(window) == 2
            and all(type(t) is int for t in window)
            and window[0] <= window[1]
        )
    else:
        _require(window is None)
    shown, available, inc_fallback, exc_fallback, removed, excluded = result
    _require(
        type(shown) is list
        and inc_fallback is False
        and exc_fallback is False
        and all(type(n) is int for n in (available, removed, excluded))
    )
    _require(
        0 <= excluded <= len(logs) - removed <= len(logs) and 0 <= available <= len(logs) - removed - excluded
    )
    return shown, available, removed, excluded


def _measure(logs, params, window, result):
    shown, available, removed, excluded = _inputs(logs, params, window, result)
    inc, exc = (_matcher(params[k]) for k in ("filter", "exclude_filter"))
    # Four cells for each time outcome, grouped by the two text predicates.
    cells = {key: [0, 0, 0, 0] for key in ("inside", "outside", "bypassed", "unbounded")}
    index = 0
    for line in logs:
        content = line.content
        _require(type(content) is str)
        miss = inc is not None and inc.search(content) is None
        drop = exc is not None and exc.search(content) is not None
        clock = _clock(line.timestamp_ms, window)
        cells[clock][int(miss) * 2 + int(drop)] += 1
        if not miss and not drop and clock != "outside":
            offset = index - (available - len(shown))
            if offset >= 0:
                _require(offset < len(shown) and shown[offset] is line)
            index += 1
    _require(index == available and len(shown) == min(available, params["limit"] or available))
    _require(
        removed == sum(c[2] + c[3] for c in cells.values()) and excluded == sum(c[1] for c in cells.values())
    )
    active = tuple(f for f in ("filter", "exclude_filter") if params[f])
    options = []
    for n in range(len(active) + 1):
        for clear in combinations(active, n):
            admitted = [
                i
                for i in range(4)
                if (not i & 2 or "filter" in clear) and (not i & 1 or "exclude_filter" in clear)
            ]
            by_time = {key: sum(counts[i] for i in admitted) for key, counts in cells.items()}
            eligible = sum(by_time.values()) - by_time["outside"]
            options.append(
                {
                    "clear": list(clear),
                    "eligible": eligible,
                    "shown": min(eligible, params["limit"] or eligible),
                    **by_time,
                }
            )
    _require(options[0]["eligible"] == available)
    return {"total": len(logs), "matched": len(logs) - removed, "excluded": excluded, "options": options}


def observe(logs, params, window_ms, result):
    """Read sorted inputs and the actual inclusive window from this invocation, never a second clock.

    Return None on an unsupported observation. The caller must always use the original
    tool result. Aggregates neither change a reply nor authorize a second dispatch.
    """
    try:
        return _measure(logs, params, window_ms, result)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        return None


def empty_methods(params, *, total, matched, excluded):
    """Predeclare which contrasts can be observed without re-evaluating an opaque pattern."""
    _require(log_stages._scope(params))
    include, exclude = params["filter"], params["exclude_filter"]
    log_stages.bounds(
        total,
        matched,
        excluded,
        include=bool(include),
        exclude=bool(exclude),
        window=bool(params["start_time"]),
        identical=bool(include and include == exclude),
    )
    active = tuple(k for k in ("filter", "exclude_filter") if params[k])
    if all(log_retry_bounds._literals(params[k]) is not None for k in active):
        return None
    methods = {(): "baseline"}
    if len(active) == 2:
        for key, remaining, no_loss in (
            ("filter", exclude, total == matched),
            ("exclude_filter", include, excluded == 0),
        ):
            if no_loss:
                method = "baseline"
            elif log_retry_bounds._literals(remaining) is not None:
                method = "literal"
            else:
                method = "withheld"
            methods[(key,)] = method
    methods[active] = "clock"
    return methods


def _empty(logs, params, window, result):
    shown, available, removed, excluded = _inputs(logs, params, window, result)
    _require(not shown and available == 0)
    summary = {"total": len(logs), "matched": len(logs) - removed, "excluded": excluded}
    methods = empty_methods(params, **summary)
    if methods is None:
        return _measure(logs, params, window, result)
    # The completed tool owns the baseline counts. They tell us how many rows
    # survived text but failed time. Never recreate the opaque text matches.
    outside = summary["matched"] - excluded
    by_time = dict.fromkeys(("inside", "outside", "bypassed", "unbounded"), 0)
    remaining = by_time.copy()
    checks = [key for key, method in methods.items() if method == "literal"]
    _require(len(checks) <= 1)
    include_only = checks == [("exclude_filter",)]
    match = _matcher(params["filter" if include_only else "exclude_filter"]) if checks else None
    for line in logs:
        _require(type(line.content) is str)
        t = _clock(line.timestamp_ms, window)
        by_time[t] += 1
        if match and bool(match.search(line.content)) == include_only:
            remaining[t] += 1
    _require(outside <= by_time["outside"])
    if match:
        _require(outside <= remaining["outside"])
        if include_only:
            _require(sum(remaining.values()) == summary["matched"])
        else:
            _require(len(logs) - sum(remaining.values()) >= excluded)
    options = []
    for clear, method in methods.items():
        if method == "withheld":
            options.append({"clear": list(clear), "method": method})
            continue
        if method == "baseline":
            times = {**dict.fromkeys(by_time, 0), "outside": outside}
        else:
            times = by_time if method == "clock" else remaining
        eligible = sum(times.values()) - times["outside"]
        options.append(
            {
                "clear": list(clear),
                "method": method,
                "eligible": eligible,
                "shown": min(eligible, params["limit"] or eligible),
                **times,
            }
        )
    return {**summary, "options": options}


def observe_empty(logs, params, window_ms, result):
    """Additional empty-page mode. Withhold only contrasts requiring an unsupported matcher."""
    try:
        return _empty(logs, params, window_ms, result)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        return None
