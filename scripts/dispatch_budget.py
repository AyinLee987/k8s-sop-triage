"""Compare first eligible drafts under a one-change limit. Never replay tools or read scores."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from types import SimpleNamespace

from scripts import dispatch_review, trajectory_cost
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


def report():
    cohort = []
    for label, messages in dispatch_review._inputs(SimpleNamespace(run=None, stdin=False)):
        if len(cohort) >= len(trajectory_cost.FILES) or label + ".json" != trajectory_cost.FILES[len(cohort)]:
            raise ValueError("unexpected run")
        cohort.append((label, scan(messages)))
    if len(cohort) != len(trajectory_cost.FILES):
        raise ValueError("incomplete cohort")
    policies = {}
    for key in budget.POLICIES:
        policies[key] = _tally(cohort, key, False)
        if key != "caller":
            policies[key + "_isolated"] = _tally(cohort, key, True)
    states = Counter(e.state for _, events in cohort for e in events)
    return {"version": 1, "runs": len(cohort), "states": dict(states), "policies": policies}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.parse_args(argv)
    try:
        result = report()
    except Exception:  # noqa: BLE001 - never include private messages and paths
        parser.exit(2, "Could not verify the learning cohort.\n")
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
