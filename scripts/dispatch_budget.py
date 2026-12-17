"""Compare first eligible drafts under a one-change limit. Never replay tools or read scores."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from types import SimpleNamespace

from scripts import dispatch_review, trajectory_cost
from triage import (
    cart_slice_draft,
    dispatch_draft,
    field_recheck,
    query_review,
    tool_coach,
    tool_evidence,
)
from triage import dispatch_budget as budget


def scan(messages):
    # Freeze issue-time observations. Never pass later tool replies or the reference answer.
    events = []
    for i, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        # The pinned counter adds this annotation after the original append.
        pending = {k: v for k, v in message.items() if k != "token_count"}
        event = budget.observe([*messages[:i], pending])
        if event.state == "invalid" or event.turn != 1 + len(events):
            raise ValueError("invalid investigation")
        events.append(event)
    if not events or events[-1].state != "empty" or any(v.state == "empty" for v in events[:-1]):
        raise ValueError("incomplete history")
    return events


def _tally(cohort, policy, isolated):
    rows, later, cases = [], 0, set()
    counts = Counter()
    for label, events in cohort:
        hit = budget.first(events, policy, isolated=isolated)
        if not hit:
            continue
        cases.add(label.split("-")[0])
        counts[hit.kind] += 1
        rows.append(
            {
                "run": label,
                "turn": hit.turn,
                "position": hit.position,
                "kind": hit.kind,
                "sibling_notices": hit.sibling_notices,
            }
        )
        later += sum(e.turn > hit.turn and e.state != "empty" for e in events)
    return {
        "runs": len(rows),
        "cases": len(cases),
        "excluded_later_batches": later,
        "by_kind": dict(counts),
        "first": rows,
    }


def _later(messages, events, policy, isolated):
    """Freeze the first choice before comparing it to any later original arguments."""
    hit = budget.first(events, policy, isolated=isolated)
    if not hit:
        return Counter()
    turns = (i for i, m in enumerate(messages) if m["role"] == "assistant")
    index = next(i for n, i in enumerate(turns, 1) if n == hit.turn)
    pending = {k: v for k, v in messages[index].items() if k != "token_count"}
    prefix = [*messages[:index], pending]
    if hit.kind == "caller_ports":
        draft = cart_slice_draft.prepare(prefix, target_only=True)
    else:
        draft = dispatch_draft.prepare(prefix, static_checks=True)
    if draft.state != "ready" or draft.positions != (hit.position,):
        raise ValueError("candidate mismatch")
    fn = draft.message["tool_calls"][hit.position - 1]["function"]
    name = fn["name"]
    params = query_review._object(fn["arguments"])
    if not params:
        raise ValueError("missing parameters")
    matches = unreadable = 0
    for i in turns:
        for row in messages[i].get("tool_calls") or ():
            other = row["function"]
            if other["name"] != name:
                continue
            later = query_review._object(other["arguments"])
            if later is None:
                unreadable += 1
                continue
            if tool_evidence.parameters_match(name, params, later) or tool_evidence.parameters_match(
                name, later, params
            ):
                matches += 1
    return Counter(
        candidates=1,
        with_later_match=int(matches > 0),
        matches=matches,
        unreadable=unreadable,
        quote_matches=matches if hit.kind.startswith("quote_") else 0,
    )


def _rechecks(messages):
    stats = Counter()
    for pos, req, _ in tool_coach._arrivals(messages[:-1], latest_only=False):
        fn = req["function"]
        if fn["name"] not in query_review.TOOLS:
            continue
        stats["queries"] += 1
        params = query_review._object(fn["arguments"])
        if (
            query_review._valid_query(query_review.TOOLS[fn["name"]], params)
            and params["namespace"] == "boutique"
        ):
            stats["supported_sources"] += 1
            if field_recheck.review(messages, source=pos["issued"]):
                stats["with_later_match"] += 1
    return stats


def report(*, later=False):
    cohort = []
    original = Counter(queries=0, supported_sources=0, with_later_match=0)
    projected = {key: Counter() for key in ("fields_isolated", "fields", "all_isolated", "all")}
    for label, messages in dispatch_review._inputs(SimpleNamespace(run=None, stdin=False)):
        if len(cohort) >= len(trajectory_cost.FILES) or label + ".json" != trajectory_cost.FILES[len(cohort)]:
            raise ValueError("unexpected run")
        events = scan(messages)
        cohort.append((label, events))
        if later:
            for key, counts in projected.items():
                counts.update(_later(messages, events, key.split("_")[0], key.endswith("_isolated")))
            original.update(_rechecks(messages))
    if len(cohort) != len(trajectory_cost.FILES):
        raise ValueError("incomplete cohort")
    policies = {}
    for key in budget.POLICIES:
        policies[key] = _tally(cohort, key, False)
        if key != "caller":
            policies[key + "_isolated"] = _tally(cohort, key, True)
    states = Counter(e.state for _, events in cohort for e in events)
    if later:
        if any(row["candidates"] != policies[key]["runs"] for key, row in projected.items()):
            raise ValueError("inconsistent cohort")
        return {"version": 1, "runs": len(cohort), "original_queries": original, "drafts": projected}
    return {"version": 1, "runs": len(cohort), "states": dict(states), "policies": policies}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--later", action="store_true", help="compare proposed and later original requests in aggregate"
    )
    args = parser.parse_args(argv)
    try:
        result = report(later=args.later)
    except Exception:  # noqa: BLE001 - never include private messages and paths
        parser.exit(2, "Could not verify the learning cohort.\n")
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
