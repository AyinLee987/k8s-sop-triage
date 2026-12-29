"""Private recheck of the reference set nominated by both pilot readers."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_claim_blind as blind
import monitor_first_gap as gap

p, need, h = gap.p, gap.need, gap.h
NAME = "FL01-r3"
NS = 1_000_000_000


def most_in_window(times, seconds):
    """One common closed application-time interval, allowing equality at both ends."""
    need(times and type(seconds) is int and seconds > 0)
    values = sorted(times)
    left = best = 0
    for i, t in enumerate(values):
        while t - values[left] > seconds * NS:
            left += 1
        best = max(best, i - left + 1)
    return best


def stated(lines):
    claim = lines[22]
    need("POST /cart/checkout" in claim and "用户口径中位 104ms" in claim)
    m = re.search(r"17 次/165s；([0-9,]+)ms", claim)
    need(m)
    times = [int(x) for x in m[1].split(",")]
    need(len(times) == len(set(times)) == 11)
    cross = lines[26]
    need(
        "43 次首页 + 241 次商品页 + 94 次购物车 + 17 次下单" in cross
        and "459 次/165s" in cross
    )
    return sorted(times)


def verify_sources(arrivals, values):
    pages = {v[0]["issued"]: v for v in arrivals}
    ids = [21, 24, 25, 26, 28]
    sources = set()
    counts = []
    for i in ids:
        pos, q, r = pages[i]
        params = json.loads(q["function"]["arguments"])
        need(q["function"]["name"] == "fetch_pod_logs")
        sources.add((params["namespace"], params["pod_name"]))
        need(
            params["start_time"] == ("-600" if i == 21 else "-165")
            and params["end_time"] is None
        )
        foot = re.findall(
            r"(?m)^Display: Showing latest (\d+) of (\d+) filtered logs", r["content"]
        )
        need(len(foot) == 1)
        shown, found = map(int, foot[0])
        need(shown == params["limit"] < found)
        counts.append(
            [i, pos["visible_from"], -int(params["start_time"]), shown, found]
        )
    need(len(sources) == 1 and [r[-1] for r in counts[1:]] == [43, 94, 17, 241])
    facts = p.m.witness._facts(arrivals)
    orders = {k: v for k, v in facts.items() if v[0].startswith("order_")}
    need(
        sorted((g, ms) for g, ms, _ in orders.values())
        == [("order_ok", x) for x in values]
    )
    by_page = []
    for i in (21, 26):
        block = p.m.witness._facts([pages[i]])
        by_page.append({k: v for k, v in block.items() if v[0].startswith("order_")})
    need(
        len(by_page[0]) == 8
        and len(by_page[1]) == 3
        and by_page[0] | by_page[1] == orders
    )
    stamps = []
    for _, _, row in p.monitor_log_scope._distinct(arrivals):
        if row["http.req.id"] in orders:
            stamps.append(blind.historical.request_sample.completion(row).end)
    need(len(stamps) == len(orders))
    return orders, {
        "pages": counts,
        "span_ns": max(stamps) - min(stamps),
        "max_in_165": most_in_window(stamps, 165),
    }


def selected(facts, params):
    times = [ms for _, ms, _ in facts.values()]
    numbers = p.bounds(facts, params)
    return [
        len(times),
        sum(round(ms) > 104 for ms in times),
        sum(ms >= 180 for ms in times),
        *numbers,
    ]


def history(raw, tokenizer, orders):
    count = p.old.log_table_eval.local_tokenizer(tokenizer)
    outside = set()
    batches, plans, _ = p.plan(raw, count, modes=("guarded",), outside=outside)
    rows = []
    for at, prefix in batches:
        visible, ignored = gap.available(plans["guarded"], outside, at)
        ids = sorted(k for k, v in visible.items() if v[2])
        views, _, _, _ = gap.cache.evaluate(prefix, visible, ignored, cache=False)
        record = {"messages": prefix}
        params = (
            *p.symptom_scope.monitor_bounds(record),
            p.population_ranks.read(record),
        )
        need(
            params[0]["orders"] == 12
            and params[0]["slow"] == 5
            and params[2]["checkout_p50_ms"] == 104
        )
        full = (1 << len(ids)) - 1

        def subset(view):
            chosen = {key: entry for key, entry in view.items() if key in orders}
            need(gap.cache.subset(chosen, orders))
            return chosen

        item = {
            "preview": selected(subset(views[0]), params),
            "raw": selected(subset(views[full]), params),
        }
        item["single_repairs"] = [
            issued
            for j, issued in enumerate(ids)
            if item["preview"][3:] != item["raw"][3:]
            and selected(subset(views[1 << j]), params)[3:] == item["raw"][3:]
        ]
        if not rows or rows[-1][1] != item:
            rows.append([at, item])
    need(batches[-1][0] == 21 and subset(views[full]) == orders)
    return rows


def audit(tokenizer):
    raw = dict(blind.pilot.verified())[NAME]
    msgs = blind.pilot.holmes_io.evidence_history(raw)
    public = [
        (i, m["content"])
        for i, m in enumerate((r for r in msgs if r["role"] == "assistant"), 1)
        if (m.get("content") or "").strip()
    ]
    need([i for i, _ in public] == [1, 21] and not re.search(r"\d", public[0][1]))
    values = stated(public[-1][1].splitlines())
    arrivals = p.m.tool_coach._arrivals(msgs[:-1], latest_only=False)
    orders, meta = verify_sources(arrivals, values)
    chosen = blind.historical.selected_bound(
        msgs[:-1], [("order_ok", t) for t in values]
    )
    rows = history(raw, tokenizer, orders)
    need(
        chosen["selected"] == len(orders)
        and chosen["minimum"] == max(rows[-1][1]["raw"][3:])
    )
    return {**meta, "claim": chosen, "timeline": rows}


if __name__ == "__main__":
    need(len(sys.argv) == 2)
    result = audit(Path(sys.argv[1]))
    need(result == h.get(gap.a.trial.ROOT / "MONITOR_CLAIMS.json")["subset"][NAME])
    print(h.encode(result))
