"""R222. Rebuild the final-decision receipt grid from private R221 archives."""

from __future__ import annotations

import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_preview as p

from triage import log_preview

m, h, need = p.m, p.h, p.need


def grid(prefix, plans, *, outside=frozenset()):
    arrivals = m.tool_coach._arrivals(prefix, latest_only=False)
    mapping = {pos["issued"]: req["id"] for pos, req, _ in arrivals}
    need(set(outside) <= {i for i, v in plans.items() if v[2]})
    for pos, req, reply in arrivals:
        if pos["issued"] in outside:
            peers = []
            need(
                p.cart._page(req, reply, fill_log_default=True, veto_pages=peers)
                is None
                and not peers
            )
    record = {"messages": prefix}
    stats, checkout = p.symptom_scope.monitor_bounds(record)
    ranks = p.population_ranks.read(record)
    need(stats == p.monitor_log_scope._summary(prefix))
    params = (stats, checkout, ranks)
    ticket = {
        k: stats[k]
        for k in ("seconds", "requests", "slow", "http_5xx", "orders", "failed")
    }
    ticket.update(
        {k: ranks[k] for k in ("p50_ms", "p90_ms", "p99_ms", "checkout_p50_ms")}
    )
    pages = []
    checked = []
    for i, (page, shown, cost) in sorted(plans.items()):
        checked.append((page, shown))
        if not cost:
            continue
        visible = log_preview.observations(shown.splitlines())
        pages.append(
            [
                i,
                page.visible_from,
                cost,
                page.preview.count,
                len(page.preview.indexes),
                *(
                    visible.get(k, 0)
                    for k in (
                        "completed_lines",
                        "slow_180ms_lines",
                        "5xx_lines",
                        "checkout_timed_lines",
                    )
                ),
            ]
        )
    errors = p.history._evidence(checked, None)
    original = p.m.witness._facts(arrivals)
    states = []
    for mask in range(1 << len(pages)):
        restored = {v[0] for k, v in enumerate(pages) if mask & (1 << k)}
        hidden = {
            mapping[i]: (page.body, shown)
            for i, (page, shown, cost) in plans.items()
            if cost and i not in restored and i not in outside
        }
        facts = p.project(arrivals, hidden)
        need(
            not m.delta(facts, original)
            and p.history._evidence(checked, restored) == errors
        )
        states.append([len(facts), *p.bounds(facts, params)])
    return {"ticket": ticket, "pages": pages, "states": states}


def audit(tokenizer):
    reference = h.get(p.RESULT)
    need(
        h.digest(reference)
        == "06bc354a9be19550bde7dc80b43de8a9bc3ef95d721731a955b7cd67166efa11"
    )
    count = p.old.log_table_eval.local_tokenizer(tokenizer)
    data = {}
    for file in p.old.trajectory_cost.sources(p.old.trajectory_cost.DEFAULT):
        src = p.old.holmes_io.read_response(file)
        batches, plans, rows = p.plan(src, count)
        case = file.stem
        prev = reference[case]
        need(prev["pages"] == rows and batches[-1][0] == prev["turns"])
        entry = grid(batches[-1][1], plans["guarded"])
        raw, legacy = prev["events"][-1][1:3]
        lost, new, c, r = legacy[0]
        need(
            not new
            and raw == entry["states"][-1]
            and entry["states"][0] == [raw[0] - lost, c, r]
        )
        data[case] = entry
    need(data.keys() == reference.keys())
    return data


if __name__ == "__main__":
    need(len(sys.argv) == 2)
    data = audit(Path(sys.argv[1]))
    need(data == h.get(m.DOC / "MONITOR_RESTORE_GRID.json"))
    print(h.digest(data))
