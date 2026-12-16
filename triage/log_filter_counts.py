"""Private row counts for one Holmes filter invocation. No history, log text or identifiers in output."""

from __future__ import annotations

import re
from itertools import combinations

from triage import log_retry_bounds, log_stages


def _require(ok):
    if not ok:
        raise ValueError("inconsistent log filter observation")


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


def _measure(logs, params, window, result):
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
    tool result; aggregates neither change a reply nor authorize a second dispatch.
    """
    try:
        return _measure(logs, params, window_ms, result)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        return None
