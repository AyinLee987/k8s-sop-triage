"""One budget for every newly visible cart page. Only the numeric summary is publishable."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from triage import (
    cart_batches,
    cart_focus,
    cart_gap_coach,
    cart_hint_recovery,
    cart_request_review,
    holmes_io,
    query_review,
    tool_coach,
    visible_failures,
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
            # A visible, otherwise verified page without a row cap is
            # still evidence of pending work. Never infer a cap for it.
            selected = cart_focus._targets(messages, issued)
            if selected and selected[0].get("limit") is None:
                continue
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


def _clock_guard(page, pos, clocks):
    # For a bounded query the planner must see the same completed
    # window, and serial lookups cannot predate already visible replies.
    args, body = page[:2]
    if args.get("start_time") is None and args.get("end_time") is None:
        return True
    stamp = cart_hint_recovery._clock(args, body)
    if stamp is None:
        return False
    scope = tuple(args[k] for k in ("namespace", "pod_name", "start_time", "end_time"))
    timeline = clocks.setdefault(scope, [])
    if any(previous > stamp and visible <= pos["turn"] for visible, previous in timeline):
        return False
    timeline.append((pos["visible_from"], stamp))
    return True


def _completed(messages, extra, limit):
    """Join a completed prefix by call ID. Arrival order need not match issue order."""
    calls, replies = [], set()
    for msg in extra:
        if msg["role"] == "assistant" and msg.get("tool_calls"):
            calls.extend(req["id"] for req in msg["tool_calls"])
        elif msg["role"] == "tool":
            replies.add(msg["tool_call_id"])
        else:
            return None
    if len(calls) > limit or set(calls) != replies:
        return None
    arrivals = tool_coach._arrivals([*messages, *extra], latest_only=False)
    return [(pos, req, reply) for pos, req, reply in arrivals if req["id"] in replies]


def _pages(messages, extra, plan, note):
    pages = _completed(messages, extra, len(plan.queries))
    if pages is None:
        return None
    clocks = {}
    chosen = {(q.issued, i) for q in plan.queries[: len(pages)] for i in q.completion_lines}
    relevant = {
        r["issued"]
        for locations in note["requests"]
        if any((item["issued"], item["completion_line"]) in chosen for item in locations)
        for r in locations
    }
    if pages:
        for pos, req, reply in tool_coach._arrivals(messages):
            if pos["issued"] in relevant and not _clock_guard(
                cart_request_review._page(req, reply), pos, clocks
            ):
                return None
    targets = {}
    results = []
    for (pos, req, reply), draft in zip(pages, plan.queries):
        page = cart_request_review._page(req, reply)
        if not page or not holmes_io._same_json(draft.params, page[0]) or not _clock_guard(page, pos, clocks):
            return None
        if draft.issued not in targets:
            targets[draft.issued] = cart_focus._targets(messages, draft.issued)[1]
        original = {i: targets[draft.issued][i] for i in draft.completion_lines}
        lines = [s.removeprefix(page[0]["pod_name"] + "/server: ") for s in page[2].splitlines()]
        if not cart_focus._matches(lines, draft.params["filter"], original, events_only=True):
            return None
        # Multiple identical markers in one reply are ambiguous even
        # though the merged view permits overlaps between separate pages.
        conflicts = set()
        pod = page[0]["pod_name"]
        visible_failures._collect(page[2], pod, pod, {}, {}, conflicts, check_start=True, single_stream=True)
        duplicates = {
            i for i, raw in original.items() if holmes_io.parse_object(raw)["http.req.id"] in conflicts
        }
        results.append((pos, draft.issued, original, lines, duplicates))
    results.sort(key=lambda r: (r[0]["visible_from"], r[0]["issued"]))
    return results


def _link(messages, extra, budget):
    plan = preview(messages, budget=budget)
    if not plan or not isinstance(extra, (list, tuple)):
        return None
    note = cart_gap_coach.advise(messages)
    pages = _pages(messages, extra, plan, note)
    if pages is None:
        return None
    view = cart_request_review.review([*messages, *extra])
    if not note or not view:
        return None
    retained = {(r["issued"], r["completion_line"]) for row in view["requests"] for r in row["references"]}
    index = {}
    conflicts = set()
    for n, locations in enumerate(note["requests"]):
        for r in locations:
            key = (r["issued"], r["completion_line"])
            index[key] = n
            if key not in retained:
                conflicts.add(n)
    found, attempted = {}, set()
    for pos, issued, original, lines, duplicates in pages:
        attempted.update(index[issued, line] for line in original)
        conflicts.update(index[issued, line] for line in duplicates)
        pairs = cart_focus._pairs(view, issued, original, pos["issued"], lines)
        for line, ref in pairs.items():
            found.setdefault(index[issued, line], {"issued": issued, "line": line, "later": ref})
    out = {"recovered": [], "unresolved": [], "pending": [], "conflict": []}
    for n, locations in enumerate(note["requests"]):
        first = locations[0]
        origin = {"issued": first["issued"], "line": first["completion_line"]}
        if n in conflicts:
            out["conflict"].append(origin)
        elif n in found:
            out["recovered"].append(found[n])
        else:
            out["unresolved" if n in attempted else "pending"].append(origin)
    return out


def link(messages, extra, *, budget):
    """Verify completed plan pages, once per initial target. Do not infer a backend cause."""
    try:
        return _link(messages, extra, budget)
    except cart_request_review._INVALID:
        return None
