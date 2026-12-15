"""Reconcile one immutable checkout observation. No schedule, fault labels or live mutations.

The caller must have linked the same synthetic session, SKU and key across all witnesses.
A single paid order, a complete list of accepted additions, no other writers and an
initially empty cart are essential. A successful RPC alone cannot certify any of this.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    effect: str | None = None
    balance: int | None = None
    mechanism: str | None = None
    cache_events: tuple[int, ...] = ()
    next_check: str | None = None


def _count(value, low=0):
    return type(value) is int and low <= value <= 1_000_000


def _effect(initial, added, paid, final):
    """Even a balanced total does not prove that the second addition was atomic."""
    diff = paid + final - initial - added
    if diff > 0:
        return "excess", diff
    if diff < 0:
        return "missing", diff
    if (paid, final) in ((initial, added), (initial + added, 0)):
        return "balanced", 0
    return "unexpected_split", 0


def _witness(observed, rows):
    """Read changes in version, independently of response order or scheduler choices."""
    if not isinstance(rows, list) or len(rows) != 10:
        return None
    initial, added, paid, middle, final = observed
    events = {key: [] for key in ("get", "add_read", "add_write", "empty")}
    version = quantity = 0
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != {"op", "action", "version", "quantity", "delta", "lines"}:
            return None
        if any(not _count(row[k]) for k in ("version", "quantity", "delta", "lines")):
            return None
        if row["lines"] != int(row["quantity"] > 0):
            return None
        op, action = row["op"], row["action"]
        if op == "get" and action == "read" and not row["delta"]:
            channel = "get"
        elif op == "empty" and action == "write" and not row["delta"] and not row["quantity"]:
            channel = "empty"
        elif op == "add" and action in ("read", "write") and row["delta"]:
            channel = "add_" + action
        else:
            return None
        if action == "write":
            version += 1
            quantity = row["quantity"]
        if (row["version"], row["quantity"]) != (version, quantity):
            return None
        events[channel].append((i, row))

    if [len(events[k]) for k in ("get", "add_read", "add_write", "empty")] != [5, 2, 2, 1]:
        return None
    start, before, checkout, intermediate, last = events["get"]
    (seed_read, seed), (a, snapshot) = events["add_read"]
    (seed_write, first), (b, commit) = events["add_write"]
    ((d, clear),) = events["empty"]
    c, receipt = checkout
    if (
        [e["quantity"] for _, e in events["get"]] != [0, initial, paid, middle, final]
        or [start[0], seed_read, seed_write, before[0], last[0]] != [1, 2, 3, 4, 10]
        or (seed["delta"], first["delta"], first["quantity"]) != (initial, initial, initial)
        or not a < b
        or not c < d < intermediate[0]
        or snapshot["delta"] != added
        or commit["delta"] != added
        or commit["quantity"] != snapshot["quantity"] + added
    ):
        return None
    # Each version is assigned on a completed cache write. Reads return the
    # version actually observed, even when the RPC finishes much later.
    v_read, v_add, v_order, v_clear = (
        snapshot["version"],
        commit["version"],
        receipt["version"],
        clear["version"],
    )
    if v_add <= v_order:
        cause = "included_in_order"
    elif v_order < v_add < v_clear:
        cause = "cleared_after_order_read"
    elif v_read < v_clear < v_add:
        cause = "stale_add_write"
    elif v_clear <= v_read:
        cause = "added_to_empty_cart"
    else:
        return None
    return cause, tuple(sorted((a, b, c, d, intermediate[0], last[0])))


def inspect(*, complete, initial, added, paid, final, middle=None, cache=None):
    """Separate a count violation from evidence for a particular read/write ordering."""
    if complete is not True:
        return Finding(next_check="coverage")
    if not all(_count(v, 1) for v in (initial, added, paid)) or not _count(final):
        return Finding(next_check="quantities")
    effect, diff = _effect(initial, added, paid, final)
    if cache is None:
        return Finding(effect, diff, next_check="cache_versions")
    if not _count(middle):
        return Finding(effect, diff, next_check="intermediate_read")
    detail = _witness((initial, added, paid, middle, final), cache)
    if detail is None:
        return Finding(effect, diff, next_check="verify_cache_scope")
    mechanism, refs = detail
    return Finding(effect, diff, mechanism, refs)
