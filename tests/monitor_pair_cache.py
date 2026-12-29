"""R226. Offline two-page projection cache on verified frontend histories only.

Every counted completion needs a supplying page. Adding more rows may reveal
a conflict and retire an identity. Optimize only if all singleton records
are fully consistent with the unabridged view. Check errors and pairs even
when completions are reused. Never expose a projected record in the report.
"""

from __future__ import annotations

import sys
from itertools import combinations
from pathlib import Path
from time import perf_counter_ns

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_restore_index as index

from scripts import monitor_revision as revision

p, need, h = index.p, index.need, index.h
DOC = revision.trial.ROOT / "MONITOR_PAIR_CACHE.json"


def subset(left, right):
    return all(k in right and right[k] == item for k, item in left.items())


def safe_union(baseline, full, one):
    # Values include canonical original rows. A count, duration or status
    # comparison alone cannot disambiguate conflicting observations.
    if not subset(baseline, full):
        return False
    supported = set(baseline)
    for data in one:
        if not subset(baseline, data) or not subset(data, full):
            return False
        supported.update(data)
    return supported == full.keys()


def enumerate_views(n, read, errors, *, cache):
    full = (1 << n) - 1
    singles = [1 << i for i in range(n)]
    pairs = [a | b for a, b in combinations(singles, 2)]
    original = read(full)
    original_errors = errors(full)
    views = {full: original}
    rebuilds = 1
    for mask in [0, *singles]:
        if mask in views:
            continue
        views[mask] = read(mask)
        rebuilds += 1
        need(errors(mask) == original_errors)
    reuse = cache and safe_union(views[0], original, [views[i] for i in singles])
    fallbacks = 0
    for mask in pairs:
        if mask in views:
            continue
        need(errors(mask) == original_errors)
        if reuse:
            first = mask & -mask
            views[mask] = views[first] | views[mask ^ first]
        else:
            views[mask] = read(mask)
            rebuilds += 1
            fallbacks += int(cache)
    return views, rebuilds, fallbacks


def evaluate(prefix, plans, outside, *, cache):
    arrivals = p.m.tool_coach._arrivals(prefix, latest_only=False)
    mapping = {pos["issued"]: req["id"] for pos, req, _ in arrivals}
    record = {"messages": prefix}
    stats, checkout = p.symptom_scope.monitor_bounds(record)
    need(stats == p.monitor_log_scope._summary(prefix))
    params = (stats, checkout, p.population_ranks.read(record))
    ids = sorted(i for i, v in plans.items() if v[2])
    checked = [(page, shown) for page, shown, _ in plans.values()]
    for pos, req, reply in arrivals:
        if pos["issued"] in outside:
            peers = []
            need(
                p.cart._page(req, reply, fill_log_default=True, veto_pages=peers)
                is None
                and not peers
            )

    def read(mask):
        hidden = {
            mapping[i]: (plans[i][0].body, plans[i][1])
            for j, i in enumerate(ids)
            if i not in outside and not mask & (1 << j)
        }
        return p.project(arrivals, hidden)

    def errors(mask):
        return p.history._evidence(
            checked, {i for j, i in enumerate(ids) if mask & (1 << j)}
        )

    views, rebuilt, fallback = enumerate_views(len(ids), read, errors, cache=cache)
    states = {k: [len(v), *p.bounds(v, params)] for k, v in views.items()}
    return views, states, rebuilt, fallback


def verify_index(views, ids, records):
    count = 0
    for first, stats in records:
        i = 1 << ids.index(first)
        for second, *expected in stats:
            j = 1 << ids.index(second)
            need(index.difference(views[i], views[i | j]) == expected)
            count += 1
    return count


def sources():
    for file in p.old.trajectory_cost.sources(p.old.trajectory_cost.DEFAULT):
        yield file.stem, p.old.holmes_io.read_response(file)
    yield from index.pilot.verified()


def audit(tokenizer, passes=3):
    count = p.old.log_table_eval.local_tokenizer(tokenizer)
    grids = {**revision.trial.archive(), **revision.a.transfer.archive()}
    records = h.get(index.DOC)
    need(
        h.digest(records)
        == "7edfb652031f0de6fb779370a20770482e3e8d1d2e6218e07ef9108fdb5a7cba"
    )
    out = {}
    timings = [[0, 0] for _ in range(passes)]
    for number, (name, data) in enumerate(sources()):
        case = grids[name]
        ids = [v[0] for v in case["pages"]]
        outside = set()
        batches, plans, _ = p.plan(data, count, modes=("guarded",), outside=outside)
        need(
            sorted(outside) == case.get("outside", [])
            and ids == sorted(i for i, v in plans["guarded"].items() if v[2])
        )
        for rep in range(passes):
            results = {}
            first = (number + rep) % 2
            for mode in (first, 1 - first):
                started = perf_counter_ns()
                results[mode] = evaluate(
                    batches[-1][1], plans["guarded"], outside, cache=bool(mode)
                )
                timings[rep][mode] += perf_counter_ns() - started
            full, states, direct, _ = results[0]
            cached, computed, rebuilt, fallback = results[1]
            need(full == cached and states == computed and direct == len(states))
            need(all(row == case["states"][mask] for mask, row in computed.items()))
            checked = verify_index(cached, ids, records.get(name, []))
            summary = {
                "pages": len(ids),
                "replays": direct,
                "rebuilt": rebuilt,
                "fallback": fallback,
                "index": checked,
                "pairs": sum(k.bit_count() == 2 for k in states),
            }
            need(out.setdefault(name, summary) == summary)
    need(out.keys() == grids.keys())
    return out, [[round(t / 1e6, 1) for t in row] for row in timings]


if __name__ == "__main__":
    need(len(sys.argv) == 2)
    data, ms = audit(Path(sys.argv[1]))
    need(data == h.get(DOC)["cases"])
    print(h.encode({"milliseconds": ms, "cases": len(data)}))
