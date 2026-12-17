"""Bounds on a matched conversion-exit to charge-entry gap, from local durations only.

Assume one verified serial attempt per call, nested measurement boundaries,
and elapsed times at a comparable rate. No absolute clocks or treatment names.
"""

from __future__ import annotations

from dataclasses import dataclass


def _duration(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative duration in nanoseconds")
    return value


@dataclass(frozen=True)
class GapBounds:
    lower_ns: int
    upper_ns: int

    def __post_init__(self):
        if _duration(self.upper_ns) < _duration(self.lower_ns):
            raise ValueError("inconsistent elapsed time bounds")

    def compare(self, printed_ns: int, *, tolerance_ns: int) -> str:
        """Check a signed printed difference. Compatibility cannot validate clock sync."""
        if type(printed_ns) is not int:
            raise ValueError("missing signed difference in nanoseconds")
        _duration(tolerance_ns)
        if printed_ns + tolerance_ns < self.lower_ns:
            return "too_short"
        if printed_ns - tolerance_ns > self.upper_ns:
            return "too_long"
        return "compatible"

    def threshold(self, cutoff_ns: int) -> str:
        if self.lower_ns >= _duration(cutoff_ns):
            return "at_least"
        if self.upper_ns < cutoff_ns:
            return "below"
        return "unresolved"


def _remaining(rpc, server):
    available = _duration(rpc) - (0 if server is None else _duration(server))
    if available < 0:
        raise ValueError("server duration exceeds its own client call")
    return available


def bound_gap(
    *,
    checkout_ns: int,
    conversion_rpc_ns: int,
    charge_rpc_ns: int,
    conversion_server_ns: int | None = None,
    charge_server_ns: int | None = None,
) -> GapBounds:
    """Include all the unresolved time on both calls in the upper bound.

    Only subtract the portions known to precede conversion exit and follow
    charge entry respectively. None leaves that entire RPC available.
    """
    lower = _duration(checkout_ns)
    left = _remaining(conversion_rpc_ns, conversion_server_ns)
    right = _remaining(charge_rpc_ns, charge_server_ns)
    return GapBounds(lower, lower + left + right)


def _portion(total, known):
    if known is None:
        return GapBounds(0, total)
    if _duration(known) > total:
        raise ValueError("boundary offset exceeds enclosing span")
    return GapBounds(known, known)


@dataclass(frozen=True)
class MarkerBounds:
    conversion_to_charge: GapBounds
    between_clients: GapBounds


def from_nested_spans(
    *,
    client_gap_ns: int,
    conversion_rpc_ns: int,
    charge_rpc_ns: int,
    conversion_server_ns: int,
    charge_server_ns: int,
    conversion_tail_ns: int | None = None,
    charge_lead_ns: int | None = None,
    after_conversion_client_ns: int | None = None,
    before_charge_client_ns: int | None = None,
) -> MarkerBounds:
    """Translate matched SDK elapsed times to application bounds.

    Required topology, in order: conversion marker A inside its receiver
    span, client span end, B, C, client span start, D inside charge's
    receiver span. Missing offsets are bounded by this topology, never
    treated as readings of zero. The two client margins share a budget.
    """
    sdk = bound_gap(
        checkout_ns=client_gap_ns,
        conversion_rpc_ns=conversion_rpc_ns,
        charge_rpc_ns=charge_rpc_ns,
        conversion_server_ns=_duration(conversion_server_ns),
        charge_server_ns=_duration(charge_server_ns),
    )
    tail = _portion(conversion_server_ns, conversion_tail_ns)
    lead = _portion(charge_server_ns, charge_lead_ns)
    after = _portion(client_gap_ns, after_conversion_client_ns)
    before = _portion(client_gap_ns, before_charge_client_ns)
    return MarkerBounds(
        conversion_to_charge=GapBounds(
            sdk.lower_ns + tail.lower_ns + lead.lower_ns,
            sdk.upper_ns + tail.upper_ns + lead.upper_ns,
        ),
        between_clients=GapBounds(
            max(0, client_gap_ns - after.upper_ns - before.upper_ns),
            client_gap_ns - after.lower_ns - before.lower_ns,
        ),
    )


def review_duration(bounds: GapBounds, *, claimed_at_least: bool, cutoff_ns: int) -> str:
    """Review one explicit threshold claim, leaving ambiguous cases open."""
    if type(claimed_at_least) is not bool or type(bounds) is not GapBounds:
        raise ValueError("invalid threshold review")
    verdict = bounds.threshold(cutoff_ns)
    if verdict == "unresolved":
        return "hold"
    return "keep" if claimed_at_least == (verdict == "at_least") else "correct"
