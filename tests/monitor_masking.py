"""Causal page-selection stress test, on copies. Run with -I -S and optionally --archives."""

from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_witness_pages as witness

from scripts import harness_session as h
from scripts import trajectory_cost, window_count_claims, window_count_preview
from triage import monitor_population, tool_coach

need = witness._require
DOC = Path(__file__).resolve().parents[1] / "docs"
RESULT = DOC / "MONITOR_MASKING.json"
ARMS = ("largest", "first", "last", "similar", "counts")
BASE = ("case", "visible", "service", "lookback_s", "clock")
EXTRA = ("total", "shown", "multiple", "include", "exclude")
DETAIL = ("matched", "excluded", "time_removed", "available")


def references():
    result = {}
    with (DOC / "WINDOW_COUNT_CLAIMS.csv").open(encoding="utf-8-sig", newline="") as fp:
        for entry in csv.DictReader(fp):
            page = {
                k: (entry[k] if k in ("case", "service") else int(entry[k] or 0))
                for k in window_count_claims.HEAD[:-2]
            }
            key = (page["case"], page["call"])
            need(key not in result and page["sent"] + 1 == page["visible"])
            result[key] = page
    need(len(result) == 532)
    return result


def batches(messages):
    """A complete batch becomes visible to the following decision. Strip all assistant prose."""
    prefix, pending, turn = [], set(), 0
    for m in messages:
        role = m["role"]
        if role == "assistant":
            calls = m["tool_calls"]
            need(not pending and calls)
            pending = {req["id"] for req in calls}
            need(len(pending) == len(calls))
            prefix.append({"role": role, "tool_calls": calls})
            turn += 1
        elif role == "tool":
            need(m["tool_call_id"] in pending)
            pending.remove(m["tool_call_id"])
            prefix.append(m)
            if not pending:
                yield turn + 1, list(prefix)
        else:
            need(not turn and role in ("user", "system"))
            if role == "user":
                prefix.append({"role": role, "content": m["content"]})
    need(turn and not pending)


def page_batch(case, prefix, visible):
    pages = []
    for pos, req, reply in tool_coach._arrivals(prefix):
        source = window_count_preview.source
        if req["function"]["name"] != source.LOG:
            continue
        state = source.compare(req, reply)
        # Unverified replies stay visible. The independent manifest must still match exactly.
        if state in ("failed", "unresolved"):
            continue
        need(state == "equal" and pos["visible_from"] == visible)
        i, turn = pos["issued"], pos["turn"]
        page = window_count_preview.inspect_page(req, reply, i, turn, visible)
        need(page is not None)
        p, stats, _ = window_count_preview.logs.read(req, reply)
        removed, available, high = window_count_preview.checks.range_counts(stats)
        pages.append(
            {
                "case": case,
                "call": i,
                "sent": turn,
                "visible": visible,
                "service": page.service,
                "lookback_s": page.seconds or 0,
                "clock": page.clock,
                "multiple": int(page.multiple),
                "include": int(bool(p["filter"])),
                "exclude": int(bool(p["exclude_filter"])),
                "total": page.total,
                "matched": page.matched,
                "excluded": stats["excluded"],
                "time_removed": removed,
                "available": available,
                "shown": stats.get("shown", 0),
                "max_in_window": high,
            }
        )
    return pages


def groups(pages, extra=()):
    by = defaultdict(list)
    for p in pages:
        if p["clock"] > 0 and p["lookback_s"] > 0:
            by[tuple(p[k] for k in (*BASE, *extra))].append(p)
    return list(by.values())


def choose(pages, arm):
    need(arm in ARMS)
    extra = {"similar": EXTRA, "counts": EXTRA + DETAIL}.get(arm, ())
    drop = set()
    for group in groups(pages, extra):
        if len(group) < 2:
            continue
        if arm in ("first", "last"):
            keep = (min if arm == "first" else max)(p["call"] for p in group)
            drop.update(p["call"] for p in group if p["call"] != keep)
        else:
            top = max(p["matched"] for p in group)
            drop.update(p["call"] for p in group if p["matched"] < top)
    return drop


def view(prefix, visible, hidden):
    arrivals = tool_coach._arrivals(prefix, latest_only=False)
    ids = {req["id"] for pos, req, _ in arrivals if pos["issued"] in hidden}
    need(len(ids) == len(hidden))
    masked = [
        dict(m, content="[masked]")
        if m["role"] == "tool" and m["tool_call_id"] in ids
        else m
        for m in prefix
    ]
    note = monitor_population.inspect(masked)
    need(note["state"] != "invalid" and note["through_turn"] == visible - 1)
    facts = witness._facts([a for a in arrivals if a[0]["issued"] not in hidden])
    need(len(facts) == note.get("visible", 0))
    return note.get("unaccounted_min", 0), facts


def delta(raw, other):
    return sum(other.get(k) != v for k, v in raw.items())


def trace(case, messages, refs):
    pending = {a: set() for a in ARMS}
    clocks, raw, changes = [], [], []
    for at, prefix in batches(messages):
        pages = page_batch(case, prefix, at)
        for p in pages:
            need(
                {k: v for k, v in p.items() if k != "clock"}
                == refs.pop((case, p["call"]))
            )
        clocks.extend([p["call"] for p in g] for g in groups(pages))
        for a in ARMS:
            pending[a].update(choose(pages, a))
        minimum, original = view(prefix, at, set())
        raw.append([minimum, len(original)])
        for mask in sorted({tuple(sorted(m)) for m in pending.values() if m}):
            low, facts = view(prefix, at, set(mask))
            restores = []
            if low < minimum:
                for call in mask:
                    bound, kept = view(prefix, at, set(mask) - {call})
                    restores.append(
                        [bound, delta(original, kept), delta(kept, original)]
                    )
            changes.append(
                [
                    at,
                    list(mask),
                    low,
                    delta(original, facts),
                    delta(facts, original),
                    restores,
                ]
            )
    return {"clocks": clocks, "raw": raw, "changes": changes}


def audit():
    refs = references()
    result = {}
    for file, messages in zip(
        trajectory_cost.FILES, witness.replay._histories(), strict=True
    ):
        case = Path(file).stem
        result[case] = trace(case, messages, refs)
    need(not refs)
    return result


def witness_check(ref, at, mask, minimum, low):
    if ref["state"] != "checked" or at != ref["turn"] + 1:
        return
    need(not ref["rejected"] and minimum == ref["minimum"])
    for key, actual in (("any_positive", low > 0), ("preserved", low == minimum)):
        test = ref[key]
        essential = set(test["intersection"])
        # Exhaustive subset counts establish that the intersection is sufficient too.
        need(
            essential <= set(ref["pages"])
            and test["sufficient"] == 2 ** (len(ref["pages"]) - len(essential))
        )
        need(actual == essential.isdisjoint(mask))


def summarize(data):
    refs = references()
    witnesses = h.get(DOC / "MONITOR_WITNESSES.json")
    need(set(witnesses) == set(data))
    result = {
        a: {
            "pages": 0,
            "cases": 0,
            "alerts": 0,
            "lost": {},
            "added": {},
            "weaker": {},
            "gone": {},
            "delayed": {},
            "lower_turns": 0,
            "misses": 0,
        }
        for a in ARMS
    }
    eligible = 0
    for case, d in data.items():
        ref = witnesses[case]
        pages = defaultdict(list)
        for c, group in enumerate(d["clocks"], 1):
            keys = set()
            for call in group:
                p = refs.pop((case, call))
                keys.add(tuple(p[k] for k in BASE[:-1]))
                need(p["lookback_s"] > 0 and 2 <= p["visible"] <= len(d["raw"]) + 1)
                pages[p["visible"]].append(dict(p, clock=c))
                eligible += 1
            need(len(keys) == 1)
        changes = iter(d["changes"])
        hidden = {a: set() for a in ARMS}
        original_at = next((i for i, (low, _) in enumerate(d["raw"], 2) if low), 0)
        need(original_at == (ref["turn"] + 1 if ref["state"] == "checked" else 0))
        first = {}
        for at, (minimum, n) in enumerate(d["raw"], 2):
            need(0 <= minimum <= n)
            for a in ARMS:
                hidden[a].update(choose(pages[at], a))
            by_mask = {(): [minimum, 0, 0]}
            for mask in sorted({tuple(sorted(m)) for m in hidden.values() if m}):
                t, calls, low, lost, added, restores = next(changes)
                need(
                    t == at
                    and tuple(calls) == mask
                    and 0 <= lost <= n
                    and added >= 0
                    and 0 <= low <= n - lost + added
                )
                need(len(restores) == (len(mask) if low < minimum else 0))
                for b, l, g in restores:
                    need(0 <= l <= n and g >= 0 and 0 <= b <= n - l + g)
                by_mask[mask] = [low, lost, added]
            for a, mask in hidden.items():
                low, lost, added = by_mask[tuple(sorted(mask))]
                witness_check(ref, at, mask, minimum, low)
                r = result[a]
                if low:
                    first.setdefault(a, at)
                r["alerts"] += int(low > 0)
                r["lower_turns"] += int(low < minimum)
                r["misses"] += int(0 == low < minimum)
                for key, flag in (
                    ("lost", lost),
                    ("added", added),
                    ("weaker", low < minimum),
                    ("gone", 0 == low < minimum),
                ):
                    if flag:
                        r[key].setdefault(case, at)
        need(next(changes, None) is None)
        for a, mask in hidden.items():
            r = result[a]
            r["cases"] += int(bool(mask))
            r["pages"] += len(mask)
            if first.get(a, 0) != original_at:
                r["delayed"][case] = [original_at, first.get(a, 0)]
    need(all(not p["lookback_s"] for p in refs.values()))
    return {
        "eligible": eligible,
        "turns": sum(len(d["raw"]) for d in data.values()),
        "alerts": sum(low > 0 for d in data.values() for low, _ in d["raw"]),
        "arms": result,
    }


if __name__ == "__main__":
    need(sys.argv[1:] in ([], ["--archives"]))
    data = h.get(RESULT)
    need(
        h.digest(data)
        == "405fd656f9128ab6b126a7e703ee1b0559d59f3f5c2ef2db2f419f27f01c76ce"
    )
    if sys.argv[1:]:
        need(audit() == data)
    print(h.encode(summarize(data)))
