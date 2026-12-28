"""Compare the old and reset-before-marker policies, in that order then reversed."""

from __future__ import annotations

import argparse
import itertools
import json
import statistics
from pathlib import Path

from . import recommendation_queue as audit
from . import recommendation_route_eval as route
from .recommendation_multiplex import check

ORDER = ("barrier", "reset", "reset", "barrier")
SAMPLES = Path(__file__).with_name("recommendation_cutoff_sample.jsonl")


def diagnostics(data):
    """Check delays at the endpoints too, independent of the enqueue policy trace."""
    stats = audit.verify(data)
    plan = data["plan"]
    calls = data["rows"]
    rows = route.measure(calls, 1, "NF", "oracle")
    check(plan.get("cuts"))
    gaps = [
        min(r["client"][0] for r in y["clients"])
        - max(r["client"][1] for r in x["clients"])
        for x, y in itertools.pairwise(calls)
    ]
    scheduled = []
    transitions = []
    crossed = late = exposed = 0
    for side in audit.SIDES:
        events = plan["hops"][side]
        blocks = events["blocks"]
        positions = audit.trailers(events["frames"])
        for j, block in enumerate(blocks):
            _, batch, arrived, entered, due, *_ = block
            start, marker, _ = plan["timeline"][batch]
            if j >= plan["cuts"][batch][side]:
                late += 1
                configured = audit.rig.settings(calls[batch]["mode"])[
                    2 if side == "local" else 3
                ]
                exposed += int(configured > 0)
                if plan["group"] == "reset":
                    check(due == arrived)
            crossed += int(arrived < marker < entered or arrived < start < entered)
        for batch, row in enumerate(calls):
            for flow in row["flows"]:
                stream = flow["stream"]
                idx = next(i for i, b in enumerate(blocks) if b[0] >= positions[stream])
                target = blocks[idx]
                ready = max(target[3:5])
                if row["phase"] != "trial":
                    continue
                for j, prior in enumerate(blocks[:idx]):
                    if (
                        prior[4] <= ready
                        or prior[4] <= prior[2]
                        or prior[5] >= prior[4]
                    ):
                        continue
                    start = blocks[j - 1][0] if j else 0
                    types = audit.in_block(events["frames"], start, prior[0])
                    if types:
                        scheduled.append(batch)
                    if prior[1] < batch:
                        transitions.append(batch)
    return {
        "policy": plan["group"],
        "after_marker_on_delayed_side": exposed,
        "overlap": stats["overlap"],
        "across_batches": sorted(set(transitions)),
        "control_wait_batches": sorted(set(scheduled)),
        "extra": sum(
            any(
                p == "S" and t != "S"
                for t, p in zip(r["expected"], r["measured"], strict=True)
            )
            for r in rows
        ),
        "incorrect": stats["mismatch"],
        "gray_retained": sum(
            r["expected"] == r["measured"] and "G" in r["expected"] for r in rows
        ),
        "missing": sum(
            any(
                p != t and t in ("G", "S")
                for t, p in zip(r["expected"], r["measured"], strict=True)
            )
            for r in rows
        ),
        "cuts_crossed": crossed,
        "arrivals_after_marker": late,
        "wait_us": stats["total_wait_us"],
        "median_gap_us": statistics.median(gaps),
        "max_gap_us": max(gaps),
        "duration_us": plan["timeline"][-1][2] - plan["timeline"][0][0],
    }


def replay(path):
    recorded = [json.loads(s) for s in path.read_bytes().splitlines()]
    check([d["plan"]["group"] for d in recorded] == list(ORDER))
    return [diagnostics(d) for d in recorded]


def run(source, folder):
    folder.mkdir(parents=True, exist_ok=False)
    with (folder / "sample.jsonl").open("x", encoding="utf8", newline="\n") as fp:
        for i, policy in enumerate(ORDER):
            target = folder / f"{i}-{policy}"
            audit.collect(source, target, policy)
            data = audit.read(target)
            fp.write(json.dumps(data, separators=(",", ":")) + "\n")
            fp.flush()
            stats = diagnostics(data)
            print(json.dumps(stats), flush=True)
            if policy == "reset" and (stats["across_batches"] or stats["missing"]):
                raise ValueError(
                    "revised run failed. Keep partial records, do not substitute."
                )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sample", type=Path, default=SAMPLES)
    p.add_argument("--collect", type=Path)
    p.add_argument("--source", type=Path)
    args = p.parse_args()
    if args.collect:
        if not args.source:
            p.error("a prepared --source is required")
        run(args.source, args.collect)
    else:
        for row in replay(args.sample):
            print(json.dumps(row))


if __name__ == "__main__":
    main()
