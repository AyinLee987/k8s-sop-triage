"""Build receipt investigations from a verified, serial --receipts capture.

Slots identify replay windows, not new payments. Each unrelated window is an
independent projection with replacement from the same six captured transactions.
Only the ticket and the requested tool pages belong in an investigator's view.
"""

from __future__ import annotations

import random

_POOL = ("P00", "P01", "P02", "P03", "R01", "R02")
_DESIGNS = (
    *((c, "full") for c in _POOL[1:]),
    *((c, m) for m in ("prefix", "hidden") for c in ("R01", "R02")),
    *((c, "positive") for c in ("R02", "P02", "P03")),
)
_METHODS = (
    "shippingservice.GetQuote",
    "paymentservice.Charge",
    "shippingservice.ShipOrder",
    "cartservice.EmptyCart",
    "emailservice.SendOrderConfirmation",
    "currencyservice.GetSupportedCurrencies",
)
_STOP = {"P01": 0, "P02": 2, "P03": 5, "R01": 1, "R02": 1}


def _matches(value, expected):
    """Require exact JSON types as well as fields (e.g. False is not a zero count)."""
    if type(value) is not type(expected):
        return False
    if type(expected) is dict:
        return value.keys() == expected.keys() and all(_matches(value[k], v) for k, v in expected.items())
    if type(expected) is list:
        return len(value) == len(expected) and all(_matches(x, y) for x, y in zip(value, expected))
    return value == expected


def _contract(case):
    """Pin the allowed messages, RPC path and capture completeness. Never export this template."""

    def read(lines):
        return {"method": "cartservice.GetCart", "status": "OK", "lines": lines}

    limit = _STOP.get(case)
    remaining = int(case not in ("P00", "P03"))
    calls = [read(0), {"method": "cartservice.AddItem", "status": "OK"}, read(1), read(1)]
    for i, method in enumerate(_METHODS):
        calls.append({"method": method, "status": "Unavailable" if i == limit else "OK"})
        if i == limit:
            break
    messages = ["request started", "placing order"]
    if not remaining:
        messages.append("order placed")
    if limit is not None:
        messages.append("request error")
    return {
        "http_status": 200 if case == "P00" else 500,
        "frontend": messages + ["request complete"],
        "cart_lines_after": remaining,
        "rpc": calls + [read(remaining)],
        "receipts": [] if case == "P01" else ["received"] if case == "R01" else ["received", "posted"],
    }


def _validated(capture):
    expected = {"cases": {c: _contract(c) for c in _POOL}, "orders": 16, "recoveries": 5, "expired_controls": 5}
    if not _matches(capture, expected):
        raise ValueError("incomplete or inconsistent receipt capture")
    return capture["cases"]


def _slots(rng, count):
    return [f"{n:06x}" for n in rng.sample(range(1 << 24), count)]


def _one(cases, case, mode, rng, slots):
    # Both noise windows use the same pool, even if the target case or visibility changes.
    windows = [(case, mode)]
    for _ in range(2):
        source = rng.choice(_POOL)
        view = rng.choice(("prefix", "hidden", "positive")) if rng.getrandbits(1) else "full"
        windows.append((source, view))

    keep = {"prefix": "received", "hidden": None, "positive": "posted"}
    visible, coverage = {}, {}
    for slot, (source, view) in zip(slots, windows):
        visible[slot] = [e for e in cases[source]["receipts"] if view == "full" or e == keep[view]]
        coverage[slot] = "complete" if view == "full" else "sampled"

    target, row = slots[0], cases[case]
    task = {
        "http_status": row["http_status"],
        "frontend": list(row["frontend"]),
        "cart_lines_after": row["cart_lines_after"],
    }
    calls = [[r["method"], r["status"]] for r in row["rpc"]]
    pages = {
        "rpc": {"slot": target, "calls": calls},
        "journal": [{"slot": s, "events": visible[s]} for s in rng.sample(slots, 3)],
        "coverage": {s: coverage[s] for s in rng.sample(slots, 3)},
    }
    posted = "posted" in visible[target]
    key = {
        "case": case,
        "mode": mode,
        "slot": target,
        "failure": next(method for method, status in calls if status == "Unavailable"),
        "posted": posted if posted or coverage[target] == "complete" else None,
        "actual": "posted" in row["receipts"],
    }
    return task, pages, key


def compose_one(capture, case, mode, rng):
    """Project one supported scenario, including paired indistinguishability controls."""
    if (case, mode) not in _DESIGNS:
        raise ValueError("unsupported receipt projection")
    return _one(_validated(capture), case, mode, rng, _slots(rng, 3))


def compose(capture, seed: int):
    """Return three separate mappings of public tickets, tool pages and private scoring data."""
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    cases = _validated(capture)
    rng = random.Random(seed)
    slots = _slots(rng, len(_DESIGNS) * 3)
    designs = list(_DESIGNS)
    rng.shuffle(designs)
    tasks, pages, key = {}, {}, {}
    for index, (case, mode) in enumerate(designs):
        name = f"T{index + 1:02d}"
        group = slots[3 * index : 3 * index + 3]
        tasks[name], pages[name], key[name] = _one(cases, case, mode, rng, group)
    return tasks, pages, key
