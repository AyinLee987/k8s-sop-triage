"""Audit the frozen decision options without asking another author or executing a tool."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from itertools import product

import repair_handoff as task

from triage.redecision import require


def _flags(plan):
    return {(i, j) for i, j, _, _ in task.findings(plan)}


def _change(index, offset, choice):
    plan = list(task.KEY)
    old = plan[index]
    plan[index] = old[:offset] + choice + old[offset + 1 :]
    return plan


def audit():
    baseline = _flags(list(task.KEY))
    batches = task.batches()
    good_requests = {
        item.options["KAB".index(code)]
        for batch, group in zip(batches, task.KEY, strict=True)
        for item, code in zip(batch, group, strict=True)
        if code != "H"
    }
    events = Counter()
    observed = {}
    positions = {}
    for i, group in enumerate(task.KEY):
        for j, target in enumerate(group):
            name = f"{i + 1}.{j + 1}"
            details = {"correct": target, "detected": [], "quiet": [], "deferred": []}
            for choice in "KABH":
                plan = _change(i, j, choice)
                flags = _flags(plan)
                hit = (i + 1, j + 1) in flags
                observed[i, j, choice] = hit
                if choice == target:
                    require(flags == baseline)
                    continue
                events["changes"] += 1
                events["other_flags"] += len(flags - {(i + 1, j + 1)})
                if choice == "H":
                    require(not hit)
                    details["deferred"].append(choice)
                    events["deferred"] += 1
                else:
                    events["tool_drafts"] += 1
                    details["detected" if hit else "quiet"].append(choice)
                    events["detected"] += hit
                    events["quiet"] += not hit
                    selected = batches[i][j].options["KAB".index(choice)]
                    if not hit and selected in good_requests:
                        details.setdefault("correct_elsewhere", []).append(choice)
                        events["correct_elsewhere"] += 1
            positions[name] = details

    # A different decision at either sibling should not change this particular
    # panel's attribution. Test this property, don't assume it holds in general.
    contexts = defaultdict(Counter)
    for options in product("KABH", repeat=3):
        group = "".join(options)
        flags = _flags([group] * len(task.KEY))
        events["batch_inputs"] += len(task.KEY)
        for i, key in enumerate(task.KEY):
            for j, choice in enumerate(group):
                hit = (i + 1, j + 1) in flags
                contexts[i, j, choice][hit] += 1
                events["different_with_peers"] += hit != observed[i, j, choice]
                events["flagged_correct_with_peers"] += hit and choice == key[j]
    require(len(contexts) == 48 and all(sum(c.values()) == 16 for c in contexts.values()))
    return {"counts": dict(events), "positions": positions, "baseline_flags": len(baseline)}


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
