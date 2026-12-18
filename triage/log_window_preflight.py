"""Conditional predictions about TimeFilter, never about whether a Pod has logs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from triage import log_precision, log_stages, log_window_delta

UPSTREAM = "upstream"
MODES = (UPSTREAM, log_precision.MODE)


@dataclass(frozen=True, repr=False)
class Window:
    requested: tuple[int, int]
    effective: tuple[int, int]
    mode: str

    @property
    def disjoint(self):
        a, b = self.requested
        c, d = self.effective
        # Both ends participate. In particular [0,830] and [0,0] share a tick.
        return b < c or d < a

    def offsets(self):
        """No absolute times or request text in a diagnostic."""
        base = self.requested[0] // 1000 * 1000
        return {
            "requested_ms": [v - base for v in self.requested],
            "effective_ms": [v - base for v in self.effective],
        }


def predict(params, *, mode):
    """Model the pinned implementations on a narrow common domain, before any reply.

    A caller doing a replay must explicitly supply its hypothetical executor.
    The page footer echoes the request and is not a signal of the runtime mode.
    """
    if mode not in MODES or not log_stages._scope(params):
        return None
    if any(params[k] == "null" for k in ("filter", "exclude_filter")):
        return None
    requested = log_window_delta.requested(params)
    if requested is None:
        return None
    for key, ms in zip(("start_time", "end_time"), requested, strict=True):
        # The two pinned converters take int(seconds) and int(seconds * 1000)
        # via datetime.timestamp(). Reject dates/rounding outside our model.
        value = params[key]
        if not 946_684_800_000 <= ms < 2_145_916_800_000:  # UTC 2000 through 2037
            return None
        seconds = datetime.fromisoformat(value).timestamp()
        if int(seconds) != ms // 1000 or int(seconds * 1000) != ms:
            return None
    start, end = requested
    effective = (start // 1000 * 1000, end // 1000 * 1000) if mode == UPSTREAM else requested
    return Window(requested, effective, mode)


def expansion(previous, current, *, mode):
    """Require the same target, text conditions & limit and a strict requested superset."""
    before, after = predict(previous, mode=mode), predict(current, mode=mode)
    if (
        not before
        or not after
        or any(previous[k] != current[k] for k in previous if k not in ("start_time", "end_time"))
    ):
        return None
    a, b = before.requested
    c, d = after.requested
    if (a, b) == (c, d) or not c <= a < b <= d:
        return None
    if before.effective == after.effective:
        return "unchanged"
    return "expanded"
