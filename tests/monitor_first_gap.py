"""R227. Audit the first difference using only evidence visible at each decision."""

from __future__ import annotations

import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_pair_cache as cache
import monitor_restore_grid as matrix

from scripts import monitor_restore_attribution as a

p, h, need = cache.p, a.h, a.require
DOC = a.trial.ROOT / "MONITOR_FIRST_GAP.json"


def available(plans, outside, at):
    visible = {i: value for i, value in plans.items() if value[0].visible_from <= at}
    return visible, outside.intersection(visible)


def observe(at, prefix, visible, excluded):
    arrivals = p.m.tool_coach._arrivals(prefix, latest_only=False)
    ids = {pos["issued"]: req["id"] for pos, req, _ in arrivals}
    need(visible.keys() <= ids.keys())
    hidden = {
        ids[i]: (page.body, shown)
        for i, (page, shown, cost) in visible.items()
        if cost and i not in excluded
    }
    checked = [(page, shown) for page, shown, _ in visible.values()]
    need(p.history._evidence(checked, set()) == p.history._evidence(checked, None))
    record = {"messages": prefix}
    stats, checkout = p.symptom_scope.monitor_bounds(record)
    need(stats == p.monitor_log_scope._summary(prefix))
    params = (stats, checkout, p.population_ranks.read(record))
    full = p.m.witness._facts(arrivals)
    preview = p.project(arrivals, hidden) if hidden else full
    need(cache.subset(preview, full))
    raw, compressed = p.bounds(full, params), p.bounds(preview, params)
    original = p.m.monitor_population.inspect(prefix)
    need(
        original["state"] != "invalid"
        and original["through_turn"] + 1 == at
        and original.get("visible", 0) == len(full)
        and original.get("unaccounted_min", 0) == max(raw)
    )
    if max(raw):
        need(raw == [original["count_min"], original["rank_min"]])
    return [at, len(preview), *compressed, len(full), *raw]


def verify(prefix, visible, excluded, case):
    views, states, _, _ = cache.evaluate(prefix, visible, excluded, cache=False)
    need(all(case["states"][mask] == v for mask, v in states.items()))
    need(
        cache.safe_union(
            views[0],
            views[(1 << len(case["pages"])) - 1],
            [views[1 << i] for i in range(len(case["pages"]))],
        )
    )
    for mask in views:
        if mask.bit_count() == 2:
            lo = mask & -mask
            need(views[mask] == views[lo] | views[mask ^ lo])


def trace(batches, plans, outside):
    observations = []
    triggered = None
    for at, prefix in batches:
        visible, excluded = available(plans, outside, at)
        row = observe(at, prefix, visible, excluded)
        observations.append(row)
        if row[2:4] != row[5:7]:
            triggered = matrix.grid(prefix, visible, outside=excluded)
            need(
                triggered["states"][0] == row[1:4]
                and triggered["states"][-1] == row[4:]
            )
            verify(prefix, visible, excluded, triggered)
            break
    return {"observations": observations, "gap": triggered}


def explain(prefix, visible, excluded, case, first, second_ids):
    """Inspect a nominated path after the trial. Never add these facts to a packet."""
    views, states, _, _ = cache.evaluate(prefix, visible, excluded, cache=False)
    ids = [r[0] for r in case["pages"]]
    base = 1 << ids.index(first)
    ranks = p.population_ranks.read({"messages": prefix})
    limit = ranks["p90_ms"]
    report = []
    for second in [None, *second_ids]:
        mask = base if second is None else base | 1 << ids.index(second)
        need(
            case["states"][mask] == states[mask]
            and cache.subset(views[base], views[mask])
        )
        rows = [(g.startswith("order_"), ms) for g, ms, _ in views[mask].values()]
        bound = p.population_ranks.bound(ranks, rows)
        need(bound["unmatched_min"] == states[mask][2])
        report.append(
            {
                "second": second,
                "state": states[mask],
                "rounded_above_p90": sum(round(ms) > limit for _, ms in rows),
                "witness": bound["witness"],
            }
        )
    return report


def audit(tokenizer, *, explain_fl03=False):
    count = p.old.log_table_eval.local_tokenizer(tokenizer)
    sources = {**a.trial.archive(), **a.transfer.archive()}
    out = {}
    for name, data in cache.sources():
        outside = set()
        batches, plans, _ = p.plan(data, count, modes=("guarded",), outside=outside)
        now = plans["guarded"]
        need(name not in out and sorted(outside) == sources[name].get("outside", []))
        initial = trace(batches, now, outside)
        last = sources[name]
        if initial["gap"] is None:
            need(
                initial["observations"][-1][1:]
                == last["states"][0] + last["states"][-1]
            )
        else:
            need(initial["gap"]["ticket"] == last["ticket"])
        if explain_fl03 and name == "FL03-r2":
            at = initial["observations"][-1][0]
            prefix = next(v for turn, v in batches if turn == at)
            print(
                h.encode(
                    explain(
                        prefix,
                        *available(now, outside, at),
                        initial["gap"],
                        15,
                        [11, 30, 31, 36],
                    )
                )
            )
        out[name] = initial
    need(out.keys() == sources.keys())
    return out


if __name__ == "__main__":
    need(len(sys.argv) >= 2 and sys.argv[2:] in ([], ["--explain-fl03"]))
    data = audit(Path(sys.argv[1]), explain_fl03=bool(sys.argv[2:]))
    need(data == h.get(DOC))
    print(h.digest(data))
