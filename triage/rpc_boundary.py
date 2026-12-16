"""Duration bounds for one already instrumented, synchronous, single-attempt RPC.

Clock rates must agree over this interval. An offset is added to server
readings to obtain client time. Each timestamp has its own symmetric error
bound. No IDs, events, input times or endpoint names are returned.
"""

from __future__ import annotations

import re

_STEPS = ("send", "enqueue", "handler_start", "handler_end", "receive")
_SPANS = {
    "before_enqueue": (0, 1),
    "queued": (1, 2),
    "handler": (2, 3),
    "after_handler": (3, 4),
    "server_interval": (1, 3),
    "client_interval": (0, 4),
}
_FIELDS = {"trace_id", "attempt_id", "clock_id", "event", "time_ns", "error_ns"}
_CLOCK = re.compile(r"[a-zA-Z0-9_][-a-zA-Z0-9_.]{0,127}")


def _number(value):
    return type(value) is int and 0 <= value < 2**63


def _identity(value, length):
    return (
        type(value) is str
        and len(value) == length
        and bool(re.fullmatch("[0-9a-f]+", value))
        and value != "0" * length
    )


def _ordered(events):
    if type(events) is not list or len(events) != len(_STEPS):
        return None
    index = {}
    for row in events:
        if (
            type(row) is not dict
            or row.keys() != _FIELDS
            or type(row["event"]) is not str
            or row["event"] not in _STEPS
            or row["event"] in index
            or not _number(row["time_ns"])
            or not _number(row["error_ns"])
            or not _identity(row["trace_id"], 32)
            or not _identity(row["attempt_id"], 16)
            or type(row["clock_id"]) is not str
            or not _CLOCK.fullmatch(row["clock_id"])
        ):
            return None
        index[row["event"]] = row
    ordered = [index[key] for key in _STEPS]
    if len({(row["trace_id"], row["attempt_id"]) for row in ordered}) != 1:
        return None
    clocks = [row["clock_id"] for row in ordered]
    if clocks[0] != clocks[4] or not clocks[1] == clocks[2] == clocks[3]:
        return None
    return ordered


def measure(events, *, offset_ns=None):
    """Return inclusive nanosecond bounds, or None for ambiguous identity or impossible timing.

    All events must carry the same caller-generated attempt ID across both
    boundaries, not separate client/server span IDs. A shared clock ID
    explicitly asserts a common time base. No clock calibration is assumed
    for different IDs unless a [low, high] offset range is supplied.
    """
    rows = _ordered(events)
    if not rows:
        return None
    if offset_ns is not None and (
        type(offset_ns) is not list
        or len(offset_ns) != 2
        or any(type(v) is not int or abs(v) >= 2**63 for v in offset_ns)
        or offset_ns[0] > offset_ns[1]
    ):
        return None
    if rows[0]["clock_id"] == rows[1]["clock_id"]:
        if offset_ns is not None and not offset_ns[0] <= 0 <= offset_ns[1]:
            return None
        offset_ns = [0, 0]

    # Variables 0..4 are true instants. Variables 5 and 6 are the two
    # clock origins. An edge i->j bounds x[j]-x[i] from above.
    client, server = 5, 6
    size = 7
    bounds = [[0 if i == j else float("inf") for j in range(size)] for i in range(size)]
    if offset_ns is not None:
        bounds[client][server] = offset_ns[1]
        bounds[server][client] = -offset_ns[0]
    for i, row in enumerate(rows):
        clock = client if i in (0, 4) else server
        stamp, error = row["time_ns"], row["error_ns"]
        bounds[clock][i] = stamp + error
        bounds[i][clock] = error - stamp
        if i:
            bounds[i][i - 1] = 0

    # Close all difference constraints. Every accepted duration is bounded
    # by its enclosing client interval, even with no calibrated clock offset.
    for k in range(size):
        for i in range(size):
            for j in range(size):
                bounds[i][j] = min(bounds[i][j], bounds[i][k] + bounds[k][j])
    if any(bounds[i][i] < 0 for i in range(size)):
        return None
    return {name: [-bounds[j][i], bounds[i][j]] for name, (i, j) in _SPANS.items()}
