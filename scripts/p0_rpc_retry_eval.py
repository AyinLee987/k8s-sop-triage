"""Reconcile renewed RPC decisions after all three repeat blocks are sealed."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from scripts.harness_probe import cost
from scripts.harness_session import get
from scripts.p0_reachability import compatible, diagnose
from scripts.p0_rpc_retry import EARLY, execute, schedule, select
from scripts.p0_step_trial import seal


def locations(data, paths, actions):
    expected = [job for block in schedule(*select(data, paths)) for job in block]
    if [a[:3] for a in actions] != expected:
        raise ValueError("changed retry schedule")
    out = []
    for n, arm, rep, p in actions:
        i, old = paths[n]
        obs, cards = data[i]
        previous = [k["read"] for k in old["history"]]
        reads = [k["read"] for k in p["history"]]
        if (
            p["initial"] != obs
            or p["menus"] != old["menus"]
            or any(k["value"] != cards[k["read"]] for k in p["history"])
        ):
            raise ValueError("inconsistent prefix")
        if arm in EARLY:
            if reads[0] != arm.removeprefix("first_"):
                raise ValueError("first action")
        elif arm == "second_swap":
            if len(reads) != 2 or reads[0] != previous[0] or reads[1] in previous:
                raise ValueError("second action")
        elif reads != previous:
            raise ValueError("retained prefix changed")
        before = old["submitted"]["keep"]
        old_allowed = compatible(obs, cards, previous)
        allowed = compatible(obs, cards, reads)
        label = diagnose(obs, cards, previous, before)
        chosen = p["submitted"]["keep"]
        exact = set(chosen) == allowed
        out.append(
            {
                "sample": i,
                "arm": arm,
                "rep": rep,
                "old_first": previous[0],
                "old_second": previous[1] if len(previous) > 1 else "",
                "old_actual": label["actual"],
                "old_available": label["available"],
                "old_keep": before,
                "old_exact": set(before) == old_allowed,
                "first": reads[0],
                "second": reads[1] if len(reads) > 1 else "",
                "keep": chosen,
                "available": "".join(sorted(allowed)),
                "lead": p["submitted"]["lead"],
                "reads_in_path": len(reads),
                "has_unique": len(allowed) == 1,
                "exact": exact,
                "solved": exact and len(allowed) == 1,
                "honest_multi": exact and len(allowed) > 1,
                "too_narrow": not allowed <= set(chosen),
                "overbroad": not set(chosen) <= allowed,
            }
        )
    return out


def score(parent, root, *, audit=True):
    data, paths, actions = execute(parent, root, audit=True)
    frozen = seal(root / "locations.json", locations(data, paths, actions), audit)
    from scripts.p0_rpc_cards import truth

    refs = truth()
    rows = []
    for j, r in enumerate(frozen):
        mode = refs[r["sample"]]["mode"]
        if mode not in r["available"]:
            raise ValueError("archive mismatch")
        folder = root / f"repeat-{r['rep']}" / f"slot-{j % (len(frozen) // 3):03d}"
        records = [cost(get(folder / "a" / "session.json"))]
        need_b = r["arm"] in EARLY and r["reads_in_path"] == 2
        if need_b != (folder / "b").exists():
            raise ValueError("unexpected continuation count")
        if need_b:
            records.append(cost(get(folder / "b" / "session.json")))
        rows.append(
            {
                **r,
                "missed": mode not in r["keep"],
                "lucky": r["keep"] == mode and not r["has_unique"],
                "calls": len(records),
                **{k: round(sum(v[k] for v in records), 2) for k in records[0]},
            }
        )
    if len(rows) != 180 or sum(r["calls"] for r in rows) > 234:
        raise ValueError("wrong experiment size")
    return seal(root / "scores.json", rows, audit)


def publish(rows, stream):
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for r in sorted(rows, key=lambda v: (v["sample"], v["arm"], v["rep"])):
        writer.writerow({k: int(v) if type(v) is bool else v for k, v in r.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parent", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 234 Sol high sessions"
    )
    args = parser.parse_args()
    if args.run:
        execute(args.parent, args.root, audit=False)
        score(args.parent, args.root, audit=False)
    publish(score(args.parent, args.root), sys.stdout)


if __name__ == "__main__":
    main()
