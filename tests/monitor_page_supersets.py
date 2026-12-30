"""Private R302 replay. Publish only cardinalities and exact subset relations.

Use the local reference tokenizer environment as in tests/monitor_first_gap.py.
"""

from __future__ import annotations

import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_first_gap as first

from scripts import monitor_action_witness as w
from scripts import monitor_first_gap as frozen

h, need, cache = w.h, w.need, first.cache
DOC = w.DOC.with_name("MONITOR_PAGE_SUPERSETS.json")


def properties(views, start, options):
    # Each value binds the full canonical row, category and measured duration.
    start_mask = 1 << (start - 1)
    baseline = views[start_mask]
    expanded = {k: views[start_mask | (1 << (k - 1))] for k in options}
    safe = all(cache.subset(baseline, v) for v in expanded.values())

    def lost(left, right):
        return sum(v != right.get(k) for k, v in left.items())

    return {
        "safe": safe,
        "changes": [
            [
                k,
                len(v) - len(baseline),
                lost(baseline, v),
                [lost(v, u) for u in expanded.values()],
            ]
            for k, v in expanded.items()
        ],
    }


def audit(file):
    count = cache.p.old.log_table_eval.local_tokenizer(file)
    cohort = {}
    for stage, name, _, case, path in w.cases():
        if len(path) == 2:
            start, asked = path
            need(start != asked)
            cohort.setdefault((stage, name), {})[start] = case
    gaps = frozen.archive()
    output = []
    for name, data in cache.sources():
        if not any(n == name for _, n in cohort):
            continue
        outside = set()
        batches, plans, _ = cache.p.plan(
            data, count, modes=("guarded",), outside=outside
        )
        for stage in ("late", "early"):
            starts = cohort.get((stage, name))
            if not starts:
                continue
            at = (
                batches[-1][0] if stage == "late" else gaps[name]["observations"][-1][0]
            )
            prefix = next(rows for turn, rows in batches if turn == at)
            visible, excluded = first.available(plans["guarded"], outside, at)
            case = next(iter(starts.values()))
            need(sorted(excluded) == case.get("outside", []))
            need(
                [p[0] for p in case["pages"]]
                == sorted(i for i, v in visible.items() if v[2])
            )
            direct, states, _, _ = cache.evaluate(
                prefix, visible, excluded, cache=False
            )
            need(all(stats == case["states"][mask] for mask, stats in states.items()))
            for start in sorted(starts):
                ids = [i for i in range(1, len(case["pages"]) + 1) if i != start]
                output.append([stage, name, start, properties(direct, start, ids)])
    need(len(output) == sum(map(len, cohort.values())))
    return sorted(output)


if __name__ == "__main__":
    need(len(sys.argv) == 2)
    table = audit(Path(sys.argv[1]))
    need(table == h.get(DOC)["proof"])
    print(h.digest(table))
