"""Diagnose two-read trajectories using only the observation and archive cards.

The actual position uses the already measured alternatives, even if unread.
The visible position instead varies every unread signal over the protocol's
abstract completions. Neither calculation receives the injected mechanism.
"""

from __future__ import annotations

import math
from decimal import Decimal
from itertools import permutations

from experiments.business.currency_desk import TAGS
from experiments.business.currency_loop import possible
from triage.interval_coverage import longest_gap

_CARDS = ("direct", "callbacks", "peak")
_BUDGET = 2


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _duration(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _request(row):
    keys = ("send", "done", "elapsed")
    _require(
        isinstance(row, dict) and all(_duration(row.get(k)) for k in keys),
        "invalid request",
    )
    start, end, elapsed = (row[k] for k in keys)
    discrepancy = Decimal(str(end)) - Decimal(str(start)) - Decimal(str(elapsed))
    _require(
        start < end and elapsed > 0 and abs(discrepancy) < Decimal("0.002"),
        "inconsistent request times",
    )
    return (start, end)


def _gap(windows, ticks):
    if ticks is None:
        return None
    _require(isinstance(ticks, list), "invalid callback list")

    def micros(ms):
        # The recorded milliseconds have three decimal places. Subtracting
        # floats can turn an exact 100 ms interval into 99.99999999999999.
        _require(type(ms) in (int, float) and math.isfinite(ms), "invalid timestamp")
        value = Decimal(str(ms)) * 1000
        _require(value == int(value), "unsupported timer precision")
        return int(value)

    spans = [(micros(start), micros(end)) for start, end in windows]
    gap = longest_gap(spans, [micros(v) for v in ticks], same_clock=True, complete=True)
    return None if gap is None else gap / 1000


def _signals(obs, cards, reads, *, full=False):
    _require(
        isinstance(obs, dict) and type(obs.get("new_gap")) is bool, "invalid gap flag"
    )
    pair = obs.get("pair")
    _require(isinstance(pair, list) and len(pair) == 2, "expected two requests")
    windows = [_request(row) for row in pair]
    overlap = max(x for x, _ in windows) < min(y for _, y in windows)
    _require(
        isinstance(reads, (list, tuple))
        and len(reads) <= _BUDGET
        and all(name in _CARDS for name in reads)
        and len(set(reads)) == len(reads),
        "invalid read sequence",
    )
    needed = _CARDS if full else reads
    _require(
        isinstance(cards, dict) and all(name in cards for name in needed),
        "missing card",
    )
    values = {}
    if "direct" in needed:
        _request(cards["direct"])
        values["direct"] = cards["direct"]["elapsed"]
    if "callbacks" in needed:
        ticks = cards["callbacks"]
        gap = _gap(windows, ticks)
        _require(
            (overlap and gap is not None) or (not overlap and ticks is None),
            "invalid coverage",
        )
        values["callbacks"] = gap
    if "peak" in needed:
        _require(_duration(cards["peak"]), "invalid peak")
    return [c["elapsed"] for c in pair], overlap, values


def _allowed(elapsed, new_gap, signals, reads):
    # A high cumulative maximum or positive count need not be inside the RPCs.
    # Only the absence of a new long gap is informative without the timeline.
    direct = signals["direct"] if "direct" in reads else None
    lag = signals["callbacks"] if "callbacks" in reads else None
    names = possible(elapsed, "direct" if direct is not None else None, direct, lag)
    if not new_gap:
        names.discard("block")
    _require(names, "conflicting observations")
    return {TAGS[name] for name in names}


def compatible(obs, cards, reads) -> set[str]:
    """Return the exact compatible set without accessing unread card contents."""
    elapsed, _, signals = _signals(obs, cards, reads)
    return _allowed(elapsed, obs["new_gap"], signals, reads)


def _positions(elapsed, new_gap, signals, reads, keep):
    # Include the empty continuation: a solution already in hand costs nothing.
    reachable = []
    for n in range(len(reads) + 1):
        prefix = reads[:n]
        unused = [card for card in _CARDS if card not in prefix]
        reachable.append(
            any(
                len(_allowed(elapsed, new_gap, signals, prefix + suffix)) == 1
                for length in range(_BUDGET - n + 1)
                for suffix in permutations(unused, length)
            )
        )
    if not reachable[0]:
        return "unreachable", reachable
    for step, can_resolve in enumerate(reachable[1:]):
        if not can_resolve:
            return ("first", "second")[step], reachable
    seen = _allowed(elapsed, new_gap, signals, reads)
    if len(seen) == 1 and set(keep) == seen:
        return "none", reachable
    return "submit", reachable


def diagnose(obs, cards, reads, keep) -> dict:
    """Return retrospective reachability and a separate, observable target."""
    elapsed, overlap, signals = _signals(obs, cards, reads, full=True)
    _require(
        isinstance(keep, str)
        and keep
        and len(keep) == len(set(keep))
        and set(keep) <= set(TAGS.values()),
        "invalid final candidate set",
    )
    reads = tuple(reads)
    new_gap = obs["new_gap"]
    # Check the entire record even when an early singleton would short-circuit
    # enumeration. Inconsistent archives do not define a valid loss position.
    _allowed(elapsed, new_gap, signals, _CARDS)
    seen = _allowed(elapsed, new_gap, signals, reads)
    actual, reachable = _positions(elapsed, new_gap, signals, reads, keep)

    positions = set()
    for mechanism in seen:
        # Representatives of protocol threshold bins, never simulated receipts.
        hypothetical = {name: signals[name] for name in reads if name != "peak"}
        if "direct" not in reads:
            hypothetical["direct"] = 0 if mechanism in "HR" else 100
        if "callbacks" not in reads:
            lag = 100 if mechanism == "B" else 0
            hypothetical["callbacks"] = lag if overlap else None
        position, _ = _positions(elapsed, new_gap, hypothetical, reads, keep)
        positions.add(position)
    return {
        "actual": actual,
        "possible": sorted(positions),
        "visible": next(iter(positions)) if len(positions) == 1 else "unknown",
        "available": "".join(sorted(seen)),
        "reachable": reachable,
    }
