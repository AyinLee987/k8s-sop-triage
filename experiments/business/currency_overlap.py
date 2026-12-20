"""Challenge a cumulative lag reading with unrelated stalls outside the RPCs."""

from __future__ import annotations

import argparse
import itertools
import json
import random
import tempfile
from collections import Counter
from pathlib import Path

from triage.cumulative_peak import Peak, compare
from triage.interval_coverage import longest_gap

from . import currency_loop as lab

SAMPLE = lab.HERE / "currency_overlap_sample.jsonl"
ZONES = ("clean", "before", "after")
METHODS = ("peak", "guarded", "all_count", "new_count", "overlap")


def schedule():
    rng = random.Random(1101)
    design = list(itertools.product(lab._MODES, ["direct"], ZONES))
    return [row for _ in range(3) for row in rng.sample(design, len(design))]


def verify(record):
    plan = schedule()
    lab._verify_rows(record, [(mode, probe) for mode, probe, _ in plan])
    for r, (_, _, zone) in zip(record["rows"], plan, strict=True):
        lab._check(r["zone"] == zone)
        lab._check(lab.timing_matches(r))
        t = r["callbacks"]
        lab._check(type(t) is list and len(t) >= 2 and len(t) == r["recorded"])
        lab._check(all(type(x) in (int, float) and -10000 < x < 10000 for x in t))
        lab._check(all(a < b for a, b in itertools.pairwise(t)))
        end = max(c["done"] for c in [*r["pair"], r["check"]])
        lab._check(t[0] < 0 and t[-1] > end)
        adj = r["adjacent"]
        if zone == "clean":
            lab._check(adj is None)
        else:
            lab._check(type(adj) is list and len(adj) == 2 and all(type(x) in (int, float) for x in adj))
            a, b = adj
            lab._check(b - a >= 290 and t[0] <= a < b <= t[-1])
            if zone == "before":
                lab._check(b < 0 and r["baseline"]["max"] >= 290 and any(b <= x < 0 for x in t))
            else:
                lab._check(a > end and r["early"] >= 290 and any(end < x <= a for x in t))


def evidence(pair, ticks, before, peak, count):
    """No access to placement, server traces, injected boundaries or labels."""
    first = Peak("worker.early", "trial", before["ticks"], before["max"])
    last = Peak("worker.early", "trial", count, peak)
    state = compare(first, last, uninterrupted=True)
    guarded = peak if state and state.added and first.max_ms < 40 else None
    spans = [(c["send"], c["done"]) for c in pair]
    ends = [y for x, y in itertools.pairwise(ticks) if y - x >= 100]
    gap = longest_gap(spans, ticks, same_clock=True, complete=True)
    return {
        "peak": peak,
        "guarded": guarded,
        "all_count": len(ends),
        "new_count": sum(y > 0 for y in ends),
        "overlap": gap,
    }


def diagnose(pair, extra, signals):
    elapsed = [c["elapsed"] for c in pair]
    candidates = lab.possible(elapsed, "direct", extra["elapsed"])
    diagnoses = {}
    for name, value in signals.items():
        if name in {"all_count", "new_count"}:
            diagnoses[name] = candidates & {"block"} if value else candidates - {"block"}
        else:
            diagnoses[name] = lab.possible(elapsed, "direct", extra["elapsed"], value)
    return diagnoses


def outcome(candidates, label):
    if not candidates:
        return "conflict"
    if label not in candidates:
        return "wrong" if len(candidates) == 1 else "excluded"
    return "hit" if len(candidates) == 1 else "ambiguous"


def analyze(r):
    return diagnose(
        r["pair"], r["check"], evidence(r["pair"], r["callbacks"], r["baseline"], r["early"], r["ticks"])
    )


def summarize(record):
    verify(record)
    stats = {name: {zone: Counter() for zone in (*ZONES, "total")} for name in METHODS}
    for r in record["rows"]:
        for method, choices in analyze(r).items():
            result = outcome(choices, r["mode"])
            for k in ("total", r["zone"]):
                stats[method][k][result] += 1
    final = stats["overlap"]["total"]
    better = any(stats["overlap"][z]["hit"] > stats["new_count"][z]["hit"] for z in ("before", "after"))
    safe = final["hit"] >= 33 and final["hit"] + final["ambiguous"] == len(record["rows"])
    return {"by_method": stats, "eligible_for_trial": better and safe}


def read_record(path=SAMPLE):
    head, *rows = (json.loads(s) for s in path.read_bytes().splitlines())
    lab._check(set(head) == {"node"})
    result = {**head, "rows": rows}
    verify(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--read", type=Path, default=SAMPLE)
    group.add_argument("--measure", type=Path)
    opts = parser.parse_args()
    if opts.measure:
        if opts.measure.exists():
            parser.error("output already exists")
        with tempfile.TemporaryDirectory(prefix="rpc-overlap-") as tmp:
            folder = Path(tmp)
            lab.prepare(folder)
            record = lab.run(folder, order=schedule())
        lab.write_record(record, opts.measure)
    else:
        record = read_record(opts.read)
    print(json.dumps(summarize(record), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
