"""Recheck a 20-line preview after each batch. Run in one isolated process."""

from __future__ import annotations

import sys
from collections import Counter
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_masking as m

from scripts import frontend_preview_eval as old
from triage import cart_request_review as cart
from triage import frontend_history as history
from triage import monitor_log_scope, population, population_ranks, symptom_scope

need = m.need
h = m.h
MODES = ("guarded", "details")
RESULT = m.DOC / "MONITOR_PREVIEW.json"


def plan(data, count, *, modes=MODES, outside=None):
    """Use the original eligibility checks. Translate archive slots into issue numbers."""
    args = {}
    events = old.trajectory.observation_events(data, log_args=args)
    usage, calls = old.trajectory_cost.audit(data)
    turns = usage["llm_calls"]
    logs = {row["call"]: row for row in calls if row["tool"] == "fetch_pod_logs"}
    messages = old.holmes_io.evidence_history(data)
    need(type(data["num_compactions"]) is int and data["num_compactions"] == 0)
    need(messages[-1]["role"] == "assistant" and not messages[-1].get("tool_calls"))
    batches = list(m.batches(messages[:-1]))
    need(len(batches) == turns - 1)
    arrivals = {
        req["id"]: (pos, req, reply)
        for pos, req, reply in m.tool_coach._arrivals(batches[-1][1], latest_only=False)
    }
    plans = {mode: {} for mode in modes}
    rows = []
    for event, body, footer, _ in old.log_pages.validated_pages(
        data, events, args, {"frontend"}
    ):
        call = event["call"]
        tool = data["tool_calls"][call - 1]
        pos, req, reply = arrivals[tool["tool_call_id"]]
        issue, at = pos["issued"], pos["visible_from"]
        row = logs[call]
        need(
            at == event["visible_from"] == row["turn"] + 1
            and row["uses"] == turns + 1 - at
        )
        msg = reply["content"]
        params = args[call]
        editable = row["matched"] and old.log_pages.archived_output(
            tool, body, footer, params
        )
        before = count(msg)
        entry = [issue, at, int(issue != call)]
        for mode in modes:
            page, saved, _ = old._plan(
                msg, body, footer, params, 20, mode, count, before, editable
            )
            full = history.Reply(
                issue, at, event["target"], params["pod_name"], body, page
            )
            shown, _ = history._split(full)
            if saved:
                veto = []
                verified = cart._page(
                    req, reply, fill_log_default=True, veto_pages=veto
                )
                if not verified and outside is not None:
                    # A rejected reply cannot supply evidence or be a veto-only peer.
                    need(not veto)
                    outside.add(issue)
                else:
                    need(verified and verified[2] == body)
            need(issue not in plans[mode] and (shown != body) == bool(saved))
            plans[mode][issue] = (full, shown, saved)
            entry.append(saved)
        rows.append(entry)
    for pages in plans.values():
        check = history.inspect([v[0] for v in pages.values()], turns)
        need(
            all(
                not any(
                    d[k]
                    for k in (
                        "added_errors",
                        "lost_errors",
                        "added_pairs",
                        "lost_pairs",
                        "restored",
                    )
                )
                for d in check
            )
        )
    return batches, plans, sorted(rows)


def project(arrivals, hidden):
    """Select rows after admission. Keep veto-only pages and never rewrite receipts."""
    original = cart._page
    seen = set()

    def select(req, reply, **options):
        source = original(req, reply, **options)
        key = req["id"]
        if key not in hidden:
            return source
        full, shown = hidden[key]
        need(source and source[2] == full and key not in seen)
        seen.add(key)
        return source[0], source[1], shown, source[3]

    with patch.object(cart, "_page", select):
        facts = m.witness._facts(arrivals)
    need(seen == set(hidden))
    return facts


def bounds(facts, params):
    tally = Counter((g, ms) for g, ms, _ in facts.values())
    view = population._summary(tally, *params)
    need(view["ranks"] is not None and view["count"] == len(facts))
    return [view["count_min"], view["ranks"]["unmatched_min"]]


def minimal(costs, valid):
    """Minimize incremental reference tokens now, never future reuse."""
    if valid(frozenset()):
        return frozenset()
    if len(costs) > 10:
        need(valid(frozenset(costs)))
        return frozenset(costs)
    keys = sorted(costs)
    order = sorted(
        (sum(costs[i] for i in cand), size, cand)
        for size in range(1, len(keys) + 1)
        for cand in combinations(keys, size)
    )
    for _, _, cand in order:
        if valid(frozenset(cand)):
            return frozenset(cand)
    raise ValueError("full restoration failed")


def step(arrivals, plans, at, original, params, raw, prior):
    visible = {i: v for i, v in plans.items() if v[0].visible_from <= at}
    costs = {i: v[2] for i, v in visible.items() if v[2]}
    keys = {p["issued"]: q["id"] for p, q, _ in arrivals}
    checked = [(reply, shown) for reply, shown, _ in visible.values()]
    full_errors = history._evidence(checked, None)
    memo = {}

    def evaluate(restored):
        if restored not in memo:
            hidden = {
                keys[i]: (visible[i][0].body, visible[i][1])
                for i in costs.keys() - restored
            }
            if hidden:
                facts = project(arrivals, hidden)
                lo = bounds(facts, params)
                diff = [m.delta(original, facts), m.delta(facts, original)]
            else:
                lo, diff = raw, [0, 0]
            ok = history._evidence(checked, restored) == full_errors
            memo[restored] = ([*diff, *lo], ok)
        return memo[restored]

    baseline, ok = evaluate(frozenset())
    need(ok)
    out = [baseline]
    for exact in (False, True):
        start = prior[exact]
        need(start <= costs.keys())

        def valid(extra, st=start, all_facts=exact):
            delta, same = evaluate(st | extra)
            return (
                same
                and not delta[1]
                and delta[2:] == raw
                and (not all_facts or not delta[0])
            )

        add = minimal({i: v for i, v in costs.items() if i not in start}, valid)
        prior[exact] = start | add
        final, ok = evaluate(prior[exact])
        need(ok and final[1:] == [0, *raw] and (not exact or not final[0]))
        out.append([sorted(add), final[0]])
    return out


def trace(data, count, reference):
    batches, plans, rows = plan(data, count)
    prior = {mode: [frozenset(), frozenset()] for mode in MODES}
    result = {"pages": rows, "turns": len(batches) + 1, "events": []}
    last = None
    for (at, prefix), (lower, n) in zip(batches, reference, strict=True):
        arrivals = m.tool_coach._arrivals(prefix, latest_only=False)
        record = {"messages": prefix}
        params = (
            monitor_log_scope._summary(prefix),
            symptom_scope.monitor_bounds(record)[1],
            population_ranks.read(record),
        )
        original = m.witness._facts(arrivals)
        raw = bounds(original, params)
        need(max(raw) == lower and len(original) == n)
        note = m.monitor_population.inspect(prefix)
        need(
            note["state"] != "invalid"
            and note["through_turn"] + 1 == at
            and note.get("visible", 0) == n
            and note.get("unaccounted_min", 0) == lower
        )
        if lower:
            need(raw == [note["count_min"], note["rank_min"]])
        states = [
            step(arrivals, plans[mode], at, original, params, raw, prior[mode])
            for mode in MODES
        ]
        entry = [[n, *raw], *states]
        if entry != last:
            result["events"].append([at, *entry])
            last = entry
    return result


def audit(tokenizer):
    count = old.log_table_eval.local_tokenizer(tokenizer)
    raw = h.get(m.RESULT)
    out = {}
    for file in old.trajectory_cost.sources(old.trajectory_cost.DEFAULT):
        data = old.holmes_io.read_response(file)
        out[file.stem] = trace(data, count, raw[file.stem]["raw"])
    need(out.keys() == raw.keys())
    return out


def per_case(d, i, expected):
    """Expand sparse changes. Reuse counts are computed only during scoring."""
    first = {}
    stats = Counter()
    pages = {x[0]: (x[1], x[i + 3]) for x in d["pages"]}
    need(len(pages) == len(d["pages"]) and len(expected) == d["turns"] - 1)
    need(
        all(2 <= start <= d["turns"] and saved >= 0 for start, saved in pages.values())
    )
    states = {e[0]: e for e in d["events"]}
    need(
        len(states) == len(d["events"])
        and min(states) == 2
        and max(states) <= d["turns"]
    )
    used = [set(), set()]
    stats.update(shortened=sum(cost > 0 for _, cost in pages.values()))
    for t, (ref, num) in enumerate(expected, 2):
        if t in states:
            event = states[t]
        ready = {k: cost for k, (before, cost) in pages.items() if before <= t}
        (n, c, r), ((lost, new, c1, r1), lower, all_rows) = event[1], event[i + 2]
        need(max(c, r) == ref and n == num and 0 <= lost <= n and new >= 0)
        need(
            0 <= min(c, r) <= ref <= n
            and 0 <= min(c1, r1) <= max(c1, r1) <= n - lost + new
        )
        flags = {
            "visible": bool(ready),
            "raw": ref > 0,
            "shown": max(c1, r1) > 0,
            "lost": lost > 0,
            "new": new > 0,
            "count_change": c != c1,
            "rank_change": r != r1,
            "lower": max(c1, r1) < ref,
            "higher": max(c1, r1) > ref,
            "miss": ref > 0 == max(c1, r1),
            "residual": lower[1] > 0,
        }
        for name, flag in flags.items():
            if flag:
                first.setdefault(name, t)
                stats[name] += 1
        stats["before"] += sum(ready.values())
        need(0 <= lower[1] <= n and all_rows[1] == 0)
        for j, (tag, (added, _)) in enumerate(
            zip(("bound", "full"), (lower, all_rows), strict=True)
        ):
            need(added == sorted(set(added)) and (not added or event[0] == t))
            need(all(ready.get(k, 0) > 0 and k not in used[j] for k in added))
            used[j].update(added)
            stats[tag + "_pages"] += len(added)
            stats[tag + "_cost"] += sum(ready[k] for k in used[j])
            stats[tag + "_net"] += sum(
                cost for k, cost in ready.items() if k not in used[j]
            )
            if added:
                first.setdefault(tag, t)
    need(
        stats["bound_net"] + stats["bound_cost"]
        == stats["full_net"] + stats["full_cost"]
        == stats["before"]
    )
    return first, stats


def summarize(data):
    raw = h.get(m.RESULT)
    need(raw.keys() == data.keys())
    out = {}
    for i, mode in enumerate(MODES):
        totals = Counter()
        cases = Counter()
        timing = {}
        for case, d in data.items():
            first, stats = per_case(d, i, raw[case]["raw"])
            totals.update(stats)
            cases.update(first.keys())
            if first.get("raw") != first.get("shown"):
                timing[case] = [first.get("raw"), first.get("shown")]
        need(totals["visible"] == 362 and totals["before"] == (4383509, 2102306)[i])
        need(totals["raw"] == 130 and cases["raw"] == 11)
        out[mode] = {
            "totals": dict(totals),
            "cases": dict(cases),
            "first_changed": timing,
        }
    return out


if __name__ == "__main__":
    need(len(sys.argv) == 1 or (len(sys.argv) == 3 and sys.argv[1] == "--tokenizer"))
    data = h.get(RESULT)
    need(
        h.digest(data)
        == "06bc354a9be19550bde7dc80b43de8a9bc3ef95d721731a955b7cd67166efa11"
    )
    if len(sys.argv) == 3:
        need(audit(Path(sys.argv[2])) == data)
    print(h.encode(summarize(data)))
