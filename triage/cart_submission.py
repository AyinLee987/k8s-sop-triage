"""Optional evidence for concurrent checkouts at a serial timeline submission.

The host must establish the same isolated session, SKU, order and cache key
before exporting either receipt. RPC completion order alone cannot do this.
No query, response, submission or historical score is modified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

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
    lines = [e["lines"] for e in (start, before, f.read, middle, last)]
    if any(type(n) is not int or n not in (0, 1) for n in lines):
        return None
    shape = tuple(lines[-2:])
    if lines[:3] != [0, 1, 1] or shape == (1, 0):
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
    return Link(session, order, stop, add["id"], last["id"], observed + reports), shape


def bind(task, history):
    """Capture the joined history once, before handing independent receipts to the reviewer.

    Hosts must supply fresh session/order identities across collections. Never
    call this on the target history to relabel a receipt from another capture.
    """
    try:
        if len(history) != 4:
            return None
        context = _context(task, history)
        return context[0] if context else None
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        return None


def _matches(link, expected):
    return type(link) is Link and type(link.cutoff) is int and link == expected


def _evidence(context, counts, versions):
    if not context:
        return cart_reconcile.Finding(next_check="scope")
    expected, shape = context
    if counts is None:
        return cart_reconcile.Finding(next_check="quantities")
    if type(counts) is not Counts or counts.complete is not True or not _matches(counts.link, expected):
        return cart_reconcile.Finding(next_check="scope")
    if any(
        type(n) is not int or not 0 <= n <= 1_000_000 or int(n > 0) != lines
        for n, lines in zip((counts.middle, counts.final), shape, strict=True)
    ):
        return cart_reconcile.Finding(next_check="verify_counts")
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
        return cart_reconcile.Finding(next_check="verify_counts")
    if versions is None:
        return result
    damaged = replace(result, next_check="verify_cache_scope")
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
    return full if full.mechanism else damaged


def _review(task, history, counts, versions, *, readd):
    # A valid abstention is a point to seek more evidence, never a blame step.
    review = {"step": 5} if readd else {"submission_step": 5}
    review.update(state="unconfirmed", next_check="scope")
    try:
        context = _context(task, history)
        if not context or (context[1] == (0, 1)) != readd:
            return review
        result = _evidence(context, counts, versions)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        return review
    review["next_check"] = result.next_check
    if result.balance is None:
        return review
    review.update(balance=result.balance, effect=result.effect)
    if readd:
        conflict = counts.paid != counts.initial or counts.final != counts.added
        if conflict:
            review["state"] = "contradicted"
        if result.mechanism:
            expected = "stale_add_write" if conflict else "added_to_empty_cart"
            if result.mechanism != expected:
                return {**review, "next_check": "verify_cache_scope"}
            if not conflict:
                review["state"] = "confirmed"
    else:
        review["state"] = "explained" if result.mechanism else "counts_only"
    if result.mechanism:
        review.update(mechanism=result.mechanism, cache_events=list(result.cache_events))
    return review


def pending(task, history, request, *, counts=None, versions=None, follow_abstentions=False):
    """Keep the original review. Optionally follow up on an accepted evidence gap."""
    prior = timeline_review.pending(task, history, request)
    out = {"original": prior}
    if (
        prior["state"] != "clear"
        or len(history) != 4
        or not isinstance(request, dict)
        or request.get("op") != "submit"
    ):
        return out
    if request.get("mechanism") == "readded":
        out["readd"] = _review(task, history, counts, versions, readd=True)
    elif follow_abstentions is True and request.get("mechanism") == "insufficient_evidence":
        out["followup"] = _review(task, history, counts, versions, readd=False)
    return out


def needs_versions(task, history, request, *, counts, coverage="anomalies"):
    """Prioritize an optional version read, after reviewing independently verified counts.

    False says nothing about normality. Keep the result of pending() for
    unresolved scope or quantity checks and for any unconfirmed reports.
    """
    if coverage not in ("anomalies", "claims", "all"):
        raise ValueError("unknown checkout review coverage")
    result = pending(task, history, request, counts=counts, follow_abstentions=True)
    detail = result.get("readd") or result.get("followup")
    if not detail or detail["next_check"] != "cache_versions":
        return False
    return (
        coverage == "all"
        or (coverage == "claims" and "readd" in result)
        or detail["effect"] != "balanced"
        or detail["state"] == "contradicted"
    )
