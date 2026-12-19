"""Partition one verified cart page into private, capped follow-up previews.

No dispatch. Budget counts additional pages. Three slots per target leave
room for start, error and completion, without promising all three exist.
"""

from __future__ import annotations

from dataclasses import dataclass

from triage import cart_focus as focus
from triage import cart_lookup_clock, cart_request_review, holmes_io


@dataclass(frozen=True)
class Bundle:
    batches: tuple[focus.GroupPreview, ...]
    deferred: tuple[int, ...]


def _batch(params, issued, rows):
    keys = sorted(holmes_io.parse_object(row)["http.req.id"] for row in rows.values())
    pattern = focus._events_pattern(focus._pattern(keys))
    if len(pattern) > 1024:
        return None
    return focus.GroupPreview(issued, tuple(rows), {**params, "filter": pattern, "exclude_filter": None})


def _plan(messages, issued, budget):
    if type(budget) is not int or budget < 0:
        return None
    selected = focus._targets(messages, issued)
    if not selected:
        return None
    params, originals, _ = selected
    bundle = _partition(params, issued, originals, budget)
    return (bundle, originals) if bundle is not None else None


def _partition(params, issued, originals, budget):
    """Share the deterministic split with the offline verifier of hint follow-ups."""
    cap = params["limit"]
    if type(cap) is not int or cap < 1:
        return None
    batches = []
    positions = tuple(originals)
    used = 0
    while cap >= 3 and len(batches) < budget and used < len(positions):
        rows = {}
        item = None
        for line in positions[used : used + cap // 3]:
            trial = {**rows, line: originals[line]}
            candidate = _batch(params, issued, trial)
            if candidate is None:
                break
            rows, item = trial, candidate
        if not item or not focus._matches(rows.values(), item.params["filter"], rows, events_only=True):
            return None
        batches.append(item)
        used += len(rows)
    return Bundle(tuple(batches), positions[used:])


def preview(messages, issued, *, budget):
    """Only the initial decision's visible, cited completions determine the groups."""
    try:
        plan = _plan(messages, issued, budget)
        return plan[0] if plan else None
    except cart_request_review._INVALID:
        return None


def _link(messages, issued, extra, budget, *, require_unique):
    plan = _plan(messages, issued, budget)
    if not plan or not isinstance(extra, (list, tuple)) or len(extra) % 2:
        return None
    bundle, originals = plan
    if len(extra) > 2 * len(bundle.batches):
        return None
    clocks = cart_lookup_clock.source_clocks(messages, bundle.batches[: len(extra) // 2])
    prefix = list(messages)
    pages = []
    view = None
    for i in range(0, len(extra), 2):
        action = extra[i : i + 2]
        draft = bundle.batches[i // 2]
        result = focus._followup(prefix, action, clocks=clocks, require_unique=require_unique)
        if not result:
            return None
        later, params, lines, view, conflicts = result
        rows = {k: originals[k] for k in draft.completion_lines}
        if (
            not view
            or not holmes_io._same_json(draft.params, params)
            or not focus._matches(lines, draft.params["filter"], rows, events_only=True)
        ):
            return None
        pages.append((later, rows, lines, conflicts))
        prefix.extend(action)
    # Use the final cross-page identity and conflict check for every citation.
    found = {}
    attempted = set()
    for later, rows, lines, conflicts in pages:
        found.update(focus._pairs(view, issued, rows, later, lines, conflicts=conflicts))
        attempted.update(rows)
    return {
        "issued": issued,
        "recovered": [{"line": k, "later": found[k]} for k in originals if k in found],
        "unresolved": [k for k in originals if k in attempted and k not in found],
        "pending": [k for k in originals if k not in attempted],
    }


def link(messages, issued, extra, *, budget, require_unique=False):
    """Keep unqueried positions separate. Optionally require unique events per follow-up page."""
    if type(require_unique) is not bool:
        return None
    try:
        return _link(messages, issued, extra, budget, require_unique=require_unique)
    except cart_request_review._INVALID:
        return None
