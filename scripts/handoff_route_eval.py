"""Four routing actions, one independent historical root-binding audit."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from scripts import fv_secondary_eval as validation
from scripts import secondary_audit as learning
from scripts.handoff_route_stats import compare
from scripts.handoff_route_trial import ARMS, OPTIONS, execute
from scripts.harness_session import get
from scripts.p0_step_trial import seal


def previous(lab, parent):
    # Legacy item bindings are a safety check. Never turn a legacy extra into
    # the label 'history': the report can still contain an unresolved interval.
    learning.audited(lab, parent)
    verdicts = {k: v[2] for k, v in learning.BINDINGS.items()}
    root = parent / "validation"
    validation.assess(lab, root, audit=True)
    for c, w, _, b in get(root / "bindings.json"):
        for i, flag in b["labels"].items():
            verdicts[c, w, int(i)] = flag
    archives = {}
    for r in get(parent / "secondary" / "actions.json"):
        if r["arm"] == "path":
            archives[r["case"], r["author"], r["item"], r["rep"]] = r["move"]
    for r in get(root / "actions.json"):
        if r["arm"] == "path":
            for n, v in r["moves"].items():
                archives[r["case"], r["author"], int(n), r["rep"]] = v
    if len(verdicts) != 19 or set(archives) != {
        (*k, j) for k in verdicts for j in (1, 2)
    }:
        raise ValueError("incomplete legacy trial")
    return verdicts, archives


def results(records, labels, old):
    selected = {}
    for r in records:
        for i, v in r["choices"].items():
            key = r["case"], r["author"], int(i), r["arm"], r["rep"]
            if key in selected or (v is not None and v not in OPTIONS):
                raise ValueError("duplicate or invalid decision")
            selected[key] = v
    expected = {
        (*k, arm, j) for k in labels for arm in ("facts", *ARMS) for j in (1, 2)
    }
    if set(selected) != expected:
        raise ValueError("incomplete alignment")
    rows = []
    for k, extra in sorted(labels.items()):
        c, w, i = k
        one, two = (selected[(*k, "facts", j)] for j in (1, 2))
        label = one if one == two else None
        for rep in (1, 2):
            for arm in (*ARMS, *OPTIONS):
                action = selected[(*k, arm, rep)] if arm in ARMS else arm
                exit_root = action in ("wait", "history")
                rows.append(
                    {
                        "case": c,
                        "author": w,
                        "item": i,
                        "rep": rep,
                        "arm": arm,
                        "reference1": one,
                        "reference2": two,
                        "reference": label,
                        "decision": action,
                        "extra": extra,
                        "old_move": old[(*k, rep)],
                        "exit_root": exit_root,
                        "lost_true": extra is False and exit_root,
                        "parked_wait": label == "wait" and action == "history",
                        "invalid": action is None,
                    }
                )
    return rows


def metrics(rows):
    return {a: compare(rows, control=a) for a in ("standard", *OPTIONS)}


def assess(lab, parent, root, *, audit=True):
    papers, records = execute(lab, root, audit=True)
    labels, old = previous(lab, parent)
    if set(labels) != {(*k, int(n)) for k, p in papers.items() for n in p["secondary"]}:
        raise ValueError("mismatched reports")
    rows = results(records, labels, old)
    comparisons = {
        part: metrics([r for r in rows if r["case"].startswith(part)])
        for part in ("FL", "FV", "F")
    }
    totals = {
        arm: {
            "calls": sum(r["arm"] == arm for r in records),
            **{
                k: round(sum(r[k] for r in records if r["arm"] == arm), 2)
                for k in ("tokens", "cached", "seconds", "output")
            },
        }
        for arm in ("facts", *ARMS)
    }
    return seal(
        root / "assessment.json",
        {"rows": rows, "comparisons": comparisons, "usage": totals},
        audit,
    )


def publish(rows, stream):
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow(
            {
                k: int(v) if type(v) is bool else "?" if v is None else v
                for k, v in r.items()
            }
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("parent", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 30 Astra and 60 Sol high calls"
    )
    args = parser.parse_args()
    if args.run:
        execute(args.lab, args.root, audit=False)
        assess(args.lab, args.parent, args.root, audit=False)
    publish(assess(args.lab, args.parent, args.root)["rows"], sys.stdout)


if __name__ == "__main__":
    main()
