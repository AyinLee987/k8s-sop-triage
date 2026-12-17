"""Read application intervals from a matched pair of instrumented gRPC calls.

The caller verifies trace, order, attempts and interceptor nesting before
projecting the four spans. Each server may have its own clock origin.
"""

from __future__ import annotations

from triage.checkout_bounds import MarkerBounds, from_nested_spans


def _elapsed(start, end):
    if any(type(v) is not int or not 0 <= v < 2**63 for v in (start, end)) or start > end:
        raise ValueError("invalid local event timestamps")
    return end - start


def _span(pair):
    if type(pair) is not tuple or len(pair) != 2:
        raise ValueError("expected span start and end")
    return _elapsed(*pair)


def intervals(
    *,
    conversion_client: tuple[int, int],
    conversion_server: tuple[int, int],
    charge_client: tuple[int, int],
    charge_server: tuple[int, int],
    conversion_ready_ns: int | None = None,
    checkout_converted_ns: int | None = None,
    checkout_charging_ns: int | None = None,
    charge_received_ns: int | None = None,
) -> MarkerBounds:
    """Use local time differences only. Absent events leave a range."""
    clients = _span(conversion_client), _span(charge_client)
    servers = _span(conversion_server), _span(charge_server)
    return from_nested_spans(
        client_gap_ns=_elapsed(conversion_client[1], charge_client[0]),
        conversion_rpc_ns=clients[0],
        charge_rpc_ns=clients[1],
        conversion_server_ns=servers[0],
        charge_server_ns=servers[1],
        conversion_tail_ns=None
        if conversion_ready_ns is None
        else _elapsed(conversion_ready_ns, conversion_server[1]),
        charge_lead_ns=None if charge_received_ns is None else _elapsed(charge_server[0], charge_received_ns),
        after_conversion_client_ns=None
        if checkout_converted_ns is None
        else _elapsed(conversion_client[1], checkout_converted_ns),
        before_charge_client_ns=None
        if checkout_charging_ns is None
        else _elapsed(checkout_charging_ns, charge_client[0]),
    )
