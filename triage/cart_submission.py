"""Optional quantity and write evidence for a proposed 'readded' on a concurrent checkout.

The host must establish the same isolated session, SKU, order and cache key
before exporting either receipt. RPC completion order alone cannot do this.
No query, response, submission or historical score is modified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from triage import cart_reconcile, timeline_review


@dataclass(frozen=True, repr=False)
class Link:
    """Owner-supplied linkage, taken at capture. Never infer it from matching counts."""

    session: str
    order: str
    cutoff: int
    add: str
    final: str
    witnesses: tuple[str, ...] = ()


@dataclass(frozen=True, repr=False)
class Counts:
    link: Link
    complete: bool
    initial: int
    added: int
    paid: int
    middle: int
    final: int


@dataclass(frozen=True, repr=False)
class Versions:
    link: Link
    complete: bool
    rows: list


def _context(task, history):
    """Only the complete one-order, two-add profile with one explicit intermediate read."""
    for row in history:
        reply = row["reply"]
        if type(reply) is not dict or set(reply) != {"matches"} or type(reply["matches"]) is not list:
            return None
    f = timeline_review.frontier(task, history)
    session, stop = task["session"], task["as_of"]
    ledger = timeline_review._requested(history, "ledger", session)
    (activity,) = timeline_review._requested(history, "activity", session)
    (key,) = timeline_review._requested(history, "key", f.clear["id"])
    trace = timeline_review._requested(history, "trace", f.paid["request"])
    if (
        len(ledger) != 1
        or len(trace) != 2
        or key["session"] != session
        or f.clear["status"] != "OK"
        or type(stop) is not int
        or type(activity["since"]) is not int
    ):
        return None
    start, seed, before, middle, add, last = sorted(activity["events"], key=lambda e: e["tick"])
    events = [start, seed, before, f.read, f.paid, f.clear, middle, add, last]
    if any(
        type(e) is not dict or "error" in e or e.get("complete", True) is not True
        for e in (*events, activity, key)
    ):
        return None
    # Optional provenance may narrow an observation. Never let an
    # explicit contradiction be overruled by the enclosing request.
    if any(e.get("session", session) != session for e in (*events, activity, key)):
        return None
    if any(e.get("request", f.paid["request"]) != f.paid["request"] for e in trace):
        return None
    ticks = [e["tick"] for e in events]
    if (
        any(type(t) is not int or t < 1 for t in ticks)
        or sorted(set(ticks)) != ticks
        or not 0 <= activity["since"] <= ticks[0]
        or ticks[-1] > stop
    ):
        return None
    read, write = "cartservice.GetCart", "cartservice.AddItem"
    if [e["method"] for e in events] != [
        read,
        write,
        read,
        read,
        "paymentservice.Charge",
        "cartservice.EmptyCart",
        read,
        write,
        read,
    ]:
        return None
    if any(e["status"] != "OK" for e in events):
        return None
    if any(
        type(e["lines"]) is not int or e["lines"] != lines
        for e, lines in ((start, 0), (before, 1), (f.read, 1), (middle, 0), (last, 1))
    ):
        return None
    ids = [e["id"] for e in (*events, activity, key)]
    order = f.paid["request"]
    if any(type(x) is not str or not re.fullmatch("[0-9a-f]{24}", x) for x in (*ids, session, order)) or len(
        set(ids)
    ) != len(ids):
        return None
    # Include the seed and all early reads, even if the draft never cites
    # them. Query order is irrelevant. Event identity and observation time are not.
    observed = tuple(f"{e['id']}:{e['tick']}:{e.get('lines', '')}" for e in events)
    reports = (f"{activity['id']}:{activity['since']}", key["id"])
    return Link(session, order, stop, add["id"], last["id"], observed + reports)


def bind(task, history):
    """Capture the joined history once, before handing independent receipts to the reviewer.

    Hosts must supply fresh session/order identities across collections. Never
    call this on the target history to relabel a receipt from another capture.
    """
    try:
        if len(history) != 4:
            return None
        return _context(task, history)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        return None


def _matches(link, expected):
    return type(link) is Link and type(link.cutoff) is int and link == expected


def _review(task, history, counts, versions):
    unknown = {"step": 5, "state": "unconfirmed", "next_check": "scope"}
    expected = bind(task, history)
    if not expected:
        return unknown
    if counts is None:
        return {**unknown, "next_check": "quantities"}
    if type(counts) is not Counts or counts.complete is not True or not _matches(counts.link, expected):
        return unknown
    if (
        type(counts.middle) is not int
        or counts.middle != 0
        or type(counts.final) is not int
        or counts.final <= 0
    ):
        return {**unknown, "next_check": "verify_counts"}
    args = {
        "complete": True,
        "initial": counts.initial,
        "added": counts.added,
        "paid": counts.paid,
        "middle": counts.middle,
        "final": counts.final,
    }
    result = cart_reconcile.inspect(**args)
    if result.balance is None:
        return {**unknown, "next_check": "verify_counts"}
    # Under the exact two-add profile, a genuine re-add requires the
    # checkout to contain the seed and the final cart only the new units.
    conflict = counts.paid != counts.initial or counts.final != counts.added
    review = {
        "step": 5,
        "state": "contradicted" if conflict else "unconfirmed",
        "balance": result.balance,
        "effect": result.effect,
        "next_check": "cache_versions",
    }
    if versions is None:
        return review
    damaged = {**review, "next_check": "verify_cache_scope"}
    if (
        type(versions) is not Versions
        or versions.complete is not True
        or not _matches(versions.link, expected)
    ):
        return damaged
    try:
        full = cart_reconcile.inspect(**args, cache=versions.rows)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        return damaged
    expected_cause = "stale_add_write" if conflict else "added_to_empty_cart"
    if full.mechanism != expected_cause:
        return damaged
    return {
        **review,
        "state": "contradicted" if conflict else "confirmed",
        "next_check": None,
        "mechanism": full.mechanism,
        "cache_events": list(full.cache_events),
    }


def pending(task, history, request, *, counts=None, versions=None):
    """Return the original serial review and an independent, opt-in pre-submission check."""
    prior = timeline_review.pending(task, history, request)
    out = {"original": prior}
    if (
        prior["state"] != "clear"
        or len(history) != 4
        or not isinstance(request, dict)
        or request.get("op") != "submit"
        or request.get("mechanism") != "readded"
    ):
        return out
    try:
        out["readd"] = _review(task, history, counts, versions)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        out["readd"] = {"step": 5, "state": "unconfirmed", "next_check": "scope"}
    return out
