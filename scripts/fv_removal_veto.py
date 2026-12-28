"""Replay the FV removal vetoes. No new judge calls, no official regrades."""

import argparse
import csv
import json
import sys
from pathlib import Path

ARMS = ("base", "scope", "path")
PASSES = (1, 2)
STATES = ("归因", "无关", "待查", "未提", "不明", "invalid")
MARKS = ("extra", "cause", "unknown")
BITS = ("zero", *(f"{a}{r}" for a in ARMS for r in PASSES))
VIEWS = ("body1", "record1", "body2", "record2")
FIELDS = ("case", "author", "slot", *BITS, *VIEWS, "label")


def extract(lab, parent, folder):
    from scripts import fv_handoff as review
    from scripts import fv_handoff_eval as ev

    papers, _, _, plan, observed = review.execute(lab, parent, folder, audit=True)
    claims = {}
    jobs = [j for batch in plan["jobs"] for j in batch]
    for (phase, rep, c, a, _), item in zip(jobs, observed, strict=True):
        if phase == "prose":
            claims[c, a, rep] = ev.claims(papers[c, a], item["result"])
    moves = {(c, a, arm, rep): moved for c, a, arm, rep, _, moved in plan["table"]}
    records = []
    for (c, a), paper in sorted(papers.items()):
        for slot in sorted(paper["secondary"]):
            readings = [x or "invalid" for r in PASSES for x in claims[c, a, r][slot]]
            flags = [moves[c, a, "rule", 1][slot]] + [
                moves[c, a, arm, r][slot] for arm in ARMS for r in PASSES
            ]
            bits = ["invalid" if v is None else int(v) for v in flags]
            row = dict(zip(FIELDS[:-1], [c, a, slot, *bits, *readings], strict=True))
            records.append(row)
    if len(records) != 9 or len(claims) != 16:
        raise ValueError("unexpected archive")
    decisions(records)
    ev.reconcile(lab, parent, folder, audit=True)
    bindings = {
        (c, a): b["labels"]
        for c, a, _, b in ev.sorted_bindings(papers, ev.old_grades(lab))
    }
    for row in records:
        label = bindings[row["case"], row["author"]][row["slot"]]
        row["label"] = {True: "extra", False: "cause", None: "unknown"}[label]
    return records


def blind_gate(zero, body1, record1, body2, record2):
    """Two readings per source. Unmentioned on both sources never suffices."""
    if not {body1, record1, body2, record2} <= set(STATES):
        raise ValueError("bad reading")
    strict = body1 == body2 == record1 == record2 == "无关"
    wide = (
        body1 == body2 and record1 == record2 and {body1, record1} == {"无关", "未提"}
    )
    return {"zero": bool(zero), "strict": strict, "wide": strict or wide}


def decisions(records):
    masks = {k: set() for k in ("all", "none", "zero", "strict", "wide", *BITS[1:])}
    for row in records:
        identity = tuple(row[f] for f in FIELDS[:3])
        if (
            identity in masks["all"]
            or not all(str(row[b]) in ("0", "1", "invalid") for b in BITS)
            or row["zero"] == "invalid"
        ):
            raise ValueError("duplicate or malformed item")
        masks["all"].add(identity)
        gate = blind_gate(int(row["zero"]), *(row[k] for k in VIEWS))
        for k, v in gate.items():
            if v:
                masks[k].add(identity)
        for k in BITS[1:]:
            if str(row[k]) == "1":
                masks[k].add(identity)
    return masks


def compare(records):
    masks = decisions(records)
    targets = {
        m: {tuple(r[f] for f in FIELDS[:3]) for r in records if r["label"] == m}
        for m in MARKS
    }
    if set.union(*targets.values()) != masks["all"]:
        raise ValueError("bad label")

    def tally(proposed, allowed):
        take = proposed & allowed
        held = proposed - take
        return {
            "proposed": len(proposed),
            "allowed": [len(take & targets[m]) for m in MARKS],
            "held": [len(held & targets[m]) for m in MARKS],
            "reports": len({i[:2] for i in held}),
            "extra_vs_zero": [
                len((take - masks["zero"]) & targets["extra"]),
                len(((proposed & masks["zero"]) - take) & targets["extra"]),
            ],
        }

    diff = sorted(masks["wide"] ^ masks["strict"])
    gates = ["all", "none", "zero", "wide"] + (["strict"] if diff else [])
    profiles = {
        k: {g: tally(masks[k], masks[g]) for g in gates} for k in ("all", *BITS[1:])
    }
    # Two repetitions yield one joint decision. Count unique proposals in their union.
    agreement = {}
    for a in ARMS:
        left, right = (masks[a + str(i)] for i in PASSES)
        agreement[a] = tally(left | right, left & right)
    invalid = [
        (r["case"], r["author"], r["slot"], k)
        for r in records
        for k in BITS[1:]
        if r[k] == "invalid"
    ]
    return {
        "order": MARKS,
        "invalid": invalid,
        "strict_wide_diff": diff,
        "profiles": profiles,
        "agreement": agreement,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify", type=Path, nargs=3, metavar=("LAB", "VALIDATION", "HANDOFF")
    )
    parser.add_argument("--export", action="store_true")
    args = parser.parse_args()
    if args.verify:
        records = extract(*args.verify)
    else:
        src = Path(__file__).resolve().parents[1] / "docs" / "FV_REMOVAL_VETO.csv"
        with src.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if tuple(reader.fieldnames or ()) != FIELDS:
                raise ValueError("bad columns")
            records = list(reader)
    if args.export:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
    else:
        print(json.dumps(compare(records), ensure_ascii=False))


if __name__ == "__main__":
    main()
