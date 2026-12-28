"""Score decision locations on bounded archives after all visible histories are sealed."""

from __future__ import annotations

import argparse
import csv
import sys
from itertools import permutations
from pathlib import Path

from scripts.p0_reachability import compatible, diagnose
from scripts.p0_rpc_trial import MENU, execute
from scripts.p0_step_trial import seal


def stop_at_unique(obs, cards, actions):
    seen = []
    for card in actions:
        if len(compatible(obs, cards, seen)) == 1:
            break
        seen.append(card)
    return len(compatible(obs, cards, seen)) == 1, len(seen)


def controls(obs, cards):
    direct, nd = stop_at_unique(obs, cards, ["direct", "callbacks"])
    ticks, nt = stop_at_unique(obs, cards, ["callbacks", "direct"])
    uniform = [stop_at_unique(obs, cards, p) for p in permutations(MENU, 2)]
    return {
        "direct_first": direct,
        "direct_cost": nd,
        "ticks_first": ticks,
        "ticks_cost": nt,
        "uniform_resolved": sum(x for x, _ in uniform),
        "uniform_cost": sum(n for _, n in uniform),
    }


def locations(data, initial, paths, labels):
    seen = set()
    rows = []
    for (i, path), (other, result) in zip(paths, labels, strict=True):
        obs, cards = data[i]
        if i != other or path["initial"] != obs:
            raise ValueError("incorrect sample")
        history = path["history"]
        reads = [step["read"] for step in history]
        if any(cards[x["read"]] != x["value"] for x in history):
            raise ValueError("incorrect delivery")
        first = reads[0] if reads else "stop"
        natural = initial[i]["action"] == first
        if (i, first) in seen:
            raise ValueError("duplicate path")
        seen.add((i, first))
        choice = path["submitted"]
        keep = choice["keep"]
        target = diagnose(obs, cards, reads, keep)
        if target["actual"] not in target["possible"]:
            raise ValueError("abstract outcomes do not cover archive")
        predicted = result["location"]
        visible = target["visible"]
        at_start = compatible(obs, cards, [])
        prefix = [compatible(obs, cards, reads[:n]) for n in range(len(reads) + 1)]
        interim = history + [choice]
        answers = [
            set(x["keep"]) == allowed
            for x, allowed in zip(interim, prefix, strict=True)
        ]
        baseline = ["first", "second"][: len(reads)]
        last = baseline[-1] if baseline else "submit"
        rows.append(
            {
                "sample": i,
                "free": natural,
                "first": first,
                "second": reads[1] if len(reads) > 1 else "",
                "unique_start": len(at_start) == 1,
                "initial_candidates": "".join(sorted(at_start)),
                "used": len(reads),
                "keep": keep,
                "lead": choice["lead"],
                "lead_valid": choice["lead"] in "0" + keep,
                "matches_available": answers[-1],
                "revised": not all(answers[:-1]) and answers[-1],
                "supported_single": answers[-1] and len(keep) == 1,
                "predicted": predicted,
                **target,
                "location_ok": visible == predicted,
                "first_ok": visible == (baseline[0] if baseline else "submit"),
                "last_ok": visible == last,
                "submit_ok": visible == "submit",
                "none_ok": visible == "none",
                "uniform_location": 1 / (len(reads) + 2)
                if visible in (*baseline, "none", "submit")
                else 0,
                **controls(obs, cards),
            }
        )
    expected = {(i, k) for i in range(len(data)) for k in MENU} | {
        (i, "stop") for i, o in initial.items() if o["action"] == "stop"
    }
    if seen != expected or sum(r["free"] for r in rows) != len(data):
        raise ValueError("missing first pages")
    return sorted(rows, key=lambda x: (x["sample"], x["first"]))


def score(root, *, audit=True):
    data, initial, paths, labels = execute(root, audit=True)
    rows = locations(data, initial, paths, labels)
    seal(root / "reachability.json", rows, audit)

    from scripts.p0_rpc_cards import truth

    targets = truth()
    for (obs, cards), target in zip(data, targets, strict=True):
        if compatible(obs, cards, ["direct", "callbacks"]) != {target["mode"]}:
            raise ValueError("instrumentation or constraints inconsistent")
    public = []
    for r in rows:
        t = targets[r["sample"]]
        if t["mode"] not in r["available"]:
            raise ValueError("reference excluded by observations")
        public.append(
            {
                **r,
                **t,
                "missed": t["mode"] not in r["keep"],
                "lucky": r["keep"] == t["mode"] and not r["supported_single"],
                "honest_multi": r["matches_available"] and len(r["keep"]) > 1,
            }
        )
    return seal(root / "evaluation.json", public, audit)


def publish(rows, stream):
    def cell(value):
        if isinstance(value, list):
            return " ".join(str(cell(x)) for x in value)
        if isinstance(value, bool):
            return int(value)
        return value

    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows({k: cell(v) for k, v in row.items()} for row in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 396 Sol high sessions"
    )
    args = parser.parse_args()
    if args.run:
        execute(args.root, audit=False)
        score(args.root, audit=False)
    publish(score(args.root), sys.stdout)


if __name__ == "__main__":
    main()
