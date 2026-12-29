"""Bind R149 serial checkout logs to a fixed sequence of synthetic requests.

No user or transaction identifiers are returned. The caller must supply all lines
after readiness from two single-tenant, unrestarted containers. An arbitrary
production log would not have the isolation required by this check.
"""

from __future__ import annotations

import json
import re

from triage.log_time import timestamp_ns

START = re.compile(
    r'\[PlaceOrder\] user_id="([a-zA-Z0-9_-]{1,90})" user_currency="USD"'
)
PAID = re.compile(
    r"payment went through \(transaction_id: ([a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})\)"
)
SENT = re.compile(
    r'order confirmation email sent to "[a-zA-Z0-9_.+-]+@example\.invalid"'
)
LIMIT = 20_000_000


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def fields(items):
    need(len(items) == len(dict(items)), "duplicate key")
    return dict(items)


def decode(page, *, strict_clock=True):
    need(isinstance(page, str) and 0 < len(page) <= 1_500_000, "no checkout log")
    lines = []
    old = -1
    for line in page.splitlines():
        row = json.loads(line, object_pairs_hook=fields)
        need(
            isinstance(row, dict)
            and row.get("severity") == "info"
            and isinstance(row.get("message"), str),
            "unexpected checkout row",
        )
        at = timestamp_ns(row.get("timestamp"))
        need(at is not None and (not strict_clock or at > old), "application clock")
        lines.append((at, row["message"]))
        old = at
    return lines


def verify(readings, elapsed):
    """Replay a full ordered list [start,paid,sent] with one RPC time per triplet."""
    need(
        type(readings) is list
        and type(elapsed) is list
        and len(readings) == len(elapsed) > 0,
        "window",
    )
    result = []
    last = None
    for timing, rpc in zip(readings, elapsed, strict=True):
        need(
            type(timing) is list
            and len(timing) == 3
            and all(type(v) is int and v >= 0 for v in timing),
            "markers",
        )
        start, paid, sent = timing
        need((last is None or last < start) and start < paid < sent, "nonserial order")
        need(
            type(rpc) is int and rpc > 0 and sent - start <= rpc + LIMIT, "RPC envelope"
        )
        result.append(paid - start)
        last = sent
    return result


def bind(texts, expected, *, wall_origin=None):
    """Consume both complete streams in global schedule order; keep only relative times."""
    need(
        type(texts) is dict and set(texts) == {"A", "B"} and bool(expected), "two lanes"
    )
    # R151 binds by the predeclared serial schedule even on a clock jump.
    # Its caller checks each marker against the bracketing clocks of that RPC.
    strict = wall_origin is None
    need(strict or type(wall_origin) is int, "wall origin")
    streams = {
        lane: iter(decode(text, strict_clock=strict)) for lane, text in texts.items()
    }
    people = set()
    charges = set()
    times = []
    elapsed = []
    for lane, user, rpc in expected:
        need(lane in streams and user not in people, "repeated or unknown order")
        people.add(user)
        chunk = [next(streams[lane], None) for _ in range(3)]
        need(None not in chunk, "missing order log")
        (start, s), (paid, p), (sent, f) = chunk
        u = START.fullmatch(s)
        tx = PAID.fullmatch(p)
        need(
            u and u[1] == user and tx and tx[1] not in charges and SENT.fullmatch(f),
            "unexpected checkout sequence",
        )
        charges.add(tx[1])
        if not strict:
            need(
                f == f'order confirmation email sent to "{user}@example.invalid"',
                "unexpected confirmation",
            )
        times.append([start, paid, sent])
        elapsed.append(rpc)
    need(all(next(it, None) is None for it in streams.values()), "extra order")
    origin = times[0][0] if strict else wall_origin
    relative = [[v - origin for v in triplet] for triplet in times]
    if strict:
        verify(relative, elapsed)
    return relative
