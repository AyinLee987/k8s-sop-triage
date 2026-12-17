"""One budget for every newly visible cart page. Only the numeric summary is publishable."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from triage import (
    cart_batches,
    cart_focus,
    cart_gap_coach,
    cart_request_review,
    query_review,
)


@dataclass(frozen=True)
class Plan:
    summary: dict
    queries: tuple[cart_focus.GroupPreview, ...] = field(repr=False)


def _fingerprint(params):
    # A transient in-process equality key. Never output this string.
    return json.dumps(params, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _issued(messages):
    result = set()
    for msg in messages:
        if msg["role"] != "assistant":
            continue
        for req in msg.get("tool_calls") or []:
            fn = req["function"]
            if fn["name"] != "fetch_pod_logs":
                continue
            params = query_review._object(fn.get("arguments"))
            if params is not None:
                result.add(_fingerprint(params))
    return result


def _rank(groups):
    """Greedy new-target coverage. Resolve ties in source and line order."""
    choices = []
    visited = set()
    remaining = list(groups)
    while remaining:
        index = max(range(len(remaining)), key=lambda i: len(remaining[i][1] - visited))
        draft, targets = remaining[index]
        if not targets - visited:
            break
        remaining.pop(index)
        visited.update(targets)
        choices.append((draft, targets))
    return choices


def _plan(messages, budget):
    if type(budget) is not int or budget < 0:
        return None
    note = cart_gap_coach.advise(messages)
    if not note:
        return None
    refs = {
        (r["issued"], r["completion_line"]): n
        for n, locations in enumerate(note["requests"])
        for r in locations
    }
    existing = _issued(messages)
    unique = {}
    candidates = 0
    for source in note["sources"]:
        issued = source["issued"]
        # Determine the whole candidate set before applying the shared cap.
        bundle = cart_batches.preview(messages, issued, budget=len(refs))
        if not bundle:
            return None
        for draft in bundle.batches:
            candidates += 1
            targets = frozenset(refs[issued, i] for i in draft.completion_lines)
            key = _fingerprint(draft.params)
            _, prior = unique.setdefault(key, (draft, targets))
            if prior != targets:
                return None
    available = [group for key, group in unique.items() if key not in existing]
    ranked = _rank(available)
    chosen = ranked[:budget]
    covered = set().union(*(keys for _, keys in chosen))
    n = len(note["requests"])
    summary = {
        "decision": note["decision"],
        "positions": len(refs),
        "targets": n,
        "candidates": candidates,
        "duplicates": candidates - len(unique),
        "prior": len(unique) - len(available),
        "redundant": len(available) - len(ranked),
        "selected": len(chosen),
        "covered": len(covered),
        "pending": n - len(covered),
    }
    return Plan(summary, tuple(d for d, _ in chosen))


def preview(messages, *, budget):
    """Rank private drafts for one prefix. No receipt, action or recovery is implied."""
    try:
        return _plan(messages, budget)
    except cart_request_review._INVALID:
        return None
