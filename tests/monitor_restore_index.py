"""Original-record cross-check of preflight coverage indexes, never exporting row identities."""

from __future__ import annotations

import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_preview as p

from scripts import cfs_pilot_visibility as pilot
from scripts import monitor_restore_attribution as prior

h, need = prior.h, prior.require
DOC = prior.trial.ROOT / "MONITOR_RESTORE_INDEX.json"


def initials():
    raw = h.get(prior.DOC)
    need(h.digest(raw) == prior.DIGEST)
    cases = {**prior.trial.archive(), **prior.transfer.archive()}
    keys = {c: set() for c in cases}
    for _, case, _, row in raw:
        if row["issued"] and len(cases[case]["pages"]) >= 3:
            keys[case].add(row["issued"][0])
    return {c: sorted(v) for c, v in keys.items() if v}


def difference(old, new):
    need(all(new.get(key) == v for key, v in old.items()))
    items = [v for key, v in new.items() if key not in old]
    return [
        len(items),
        sum(g.startswith("order_") for g, _, _ in items),
        sum(ms >= 180 for _, ms, _ in items),
        sum(g.endswith("_5xx") for g, _, _ in items),
    ]


def indexes(data, case, firsts, count):
    outside = set()
    batches, plans, _ = p.plan(data, count, modes=("guarded",), outside=outside)
    need(sorted(outside) == case.get("outside", []))
    _, prefix = batches[-1]
    arrivals = p.m.tool_coach._arrivals(prefix, latest_only=False)
    keys = {pos["issued"]: q["id"] for pos, q, _ in arrivals}
    current = plans["guarded"]
    actual = sorted(i for i, (_, _, cost) in current.items() if cost)
    need(actual == [row[0] for row in case["pages"]])

    def selected(numbers):
        hidden = {
            keys[i]: (original.body, shown)
            for i, (original, shown, cost) in current.items()
            if cost and i not in numbers and i not in outside
        }
        facts = p.project(arrivals, hidden)
        mask = prior.score.mask_of(actual.index(i) for i in numbers)
        need(len(facts) == case["states"][mask][0])
        return facts

    result = []
    for i in firsts:
        before = selected({i})
        changes = [[j, *difference(before, selected({i, j}))] for j in actual if j != i]
        result.append([i, changes])
    return result


def audit(tokenizer):
    count = p.old.log_table_eval.local_tokenizer(tokenizer)
    firsts = initials()
    regular = prior.trial.archive()
    other = prior.transfer.archive()
    output = {}
    for path in p.old.trajectory_cost.sources(p.old.trajectory_cost.DEFAULT):
        k = path.stem
        if k in firsts:
            output[k] = indexes(
                p.old.holmes_io.read_response(path), regular[k], firsts[k], count
            )
    for k, data in pilot.verified():
        if k in firsts:
            output[k] = indexes(data, other[k], firsts[k], count)
    need(firsts.keys() == output.keys() and sum(map(len, output.values())) == 22)
    return output


if __name__ == "__main__":
    need(len(sys.argv) == 2)
    obj = audit(Path(sys.argv[1]))
    need(h.digest(obj) == h.digest(h.get(DOC)))
    print(h.digest(obj))
