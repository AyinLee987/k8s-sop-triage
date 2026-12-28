"""Check archived FV labels only after all the independent handoffs are sealed."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from scripts.fv_secondary_trial import PATCH, STUDY, execute
from scripts.harness_session import digest, get
from scripts.p0_step_trial import seal
from scripts.secondary_audit import rule
from scripts.secondary_review import AUTHORS
from triage.trajectory import diagnosis_block

FIXED = ("original", "all", "rule")
ARMS = (*PATCH, *FIXED)


def old_grades(lab):
    public = Path(__file__).resolve().parents[1] / "docs" / "CODEX_LIVE_V4_FULL.csv"
    out = {}
    with public.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            c, m = row["case"], row["model"]
            if c not in STUDY:
                continue
            key = c, AUTHORS[m]
            g = get(lab / "reviews" / c / "final.json")[m]
            if (
                key in out
                or row["split"] not in ("val", "validation")
                or row["effort"] != "high"
                or int(row["passed"]) != int(g["success"])
                or int(row["extra"]) != len(g["extras"])
                or int(row["causes"]) != len(g["causes"])
                or g["success"]
                != (not g["extras"] and all(t["ok"] for t in g["causes"]))
            ):
                raise ValueError("legacy grade inconsistency")
            out[key] = g
    if set(out) != {(c, a) for c in STUDY for a in AUTHORS.values()}:
        raise ValueError("incomplete validation scores")
    return out


def sorted_bindings(papers, grades):
    from scripts.fv_secondary_binding import bind

    if set(papers) != set(grades):
        raise ValueError("incomplete crosswalk")
    anchors = []
    for (c, w), p in sorted(papers.items()):
        parsed, status = diagnosis_block(p["report"])
        if status != "complete":
            raise ValueError("invalid diagnosis")
        g = grades[c, w]
        result = bind(parsed, g) if p["secondary"] else {"labels": {}}
        if result["labels"].keys() != p["secondary"].keys():
            raise ValueError("missing original position")
        anchors.append([c, w, digest([parsed, g]), result])
    return anchors


def selections(papers, actions):
    indexed = {}
    for row in actions:
        c, author, arm, rep = (row[k] for k in ("case", "author", "arm", "rep"))
        identity = c, author
        key = c, author, arm, rep
        if (
            key in indexed
            or arm not in PATCH
            or rep not in (1, 2)
            or not papers[identity]["secondary"]
        ):
            raise ValueError("unexpected session")
        if papers[identity]["secondary"].keys() != row["moves"].keys():
            raise ValueError("incomplete move list")
        indexed[key] = row["moves"]
    for (c, w), paper in sorted(papers.items()):
        slots = paper["secondary"]
        if not slots:
            continue
        for rep in (1, 2):
            for arm in FIXED:
                indexed[c, w, arm, rep] = {
                    key: (
                        rule(item.get("explains", ""))
                        if arm == "rule"
                        else arm == "all"
                    )
                    for key, item in slots.items()
                }
            for arm in PATCH:
                if (c, w, arm, rep) not in indexed:
                    raise ValueError("missing validation session")
    return indexed


def evaluate(papers, grades, bindings, actions):
    from scripts.fv_secondary_binding import project
    from scripts.fv_secondary_score import score

    chosen = selections(papers, actions)
    labels = {
        k: {int(i): m for i, m in b["labels"].items()}
        for k, b in bindings.items()
        if b["labels"]
    }
    rows = []
    full = {arm: [] for arm in ARMS}
    for arm in ARMS:
        for rep in (1, 2):
            ranges = []
            for (c, w), paper in sorted(papers.items()):
                before = int(grades[c, w]["success"])
                bounds = [before, before]
                if paper["secondary"]:
                    moves = chosen[c, w, arm, rep]
                    bounds = project(bindings[c, w], moves)
                    if len(bounds) != 2 or not 0 <= bounds[0] <= bounds[1] <= 1:
                        raise ValueError("invalid pass range")
                    for num, move in moves.items():
                        rows.append(
                            {
                                "case": c,
                                "author": w,
                                "arm": arm,
                                "rep": rep,
                                "item": int(num),
                                "move": move,
                                "expected_move": labels[c, w][int(num)],
                                "before": before,
                                "after_low": bounds[0],
                                "after_high": bounds[1],
                            }
                        )
                ranges.append((before, *bounds))
            full[arm].append(
                {
                    "passes": [sum(r[j] for r in ranges) for j in (1, 2)],
                    "gains": [
                        sum(
                            not b and bool(x) for b, x in ((r[0], r[j]) for r in ranges)
                        )
                        for j in (1, 2)
                    ],
                    "losses": [
                        sum(bool(r[0]) and not r[j] for r in ranges) for j in (2, 1)
                    ],
                }
            )
    if any(p["losses"][1] or p["gains"][1] for p in full["original"]):
        raise ValueError("legacy baseline shifted")
    measures = score(labels, rows)
    by_author = {
        author: score(
            {k: v for k, v in labels.items() if k[1] == author},
            [r for r in rows if r["author"] == author],
        )
        for author in sorted(AUTHORS.values())
    }
    usage = {
        arm: {
            k: round(sum(a[k] for a in actions if a["arm"] == arm), 2)
            for k in ("tokens", "cached", "output", "seconds")
        }
        for arm in PATCH
    }
    return {
        "all_reports": len(papers),
        "sessions": len(actions),
        "measures": measures,
        "projections": full,
        "by_author": by_author,
        "cost": usage,
        "rows": rows,
    }


def assess(lab, root, *, audit=True):
    papers, actions = execute(lab, root, audit=True)
    grades = old_grades(lab)
    anchors = seal(root / "bindings.json", sorted_bindings(papers, grades), audit)
    bindings = {(c, w): value for c, w, _, value in anchors}
    return seal(
        root / "result.json", evaluate(papers, grades, bindings, actions), audit
    )


def publish(result, stream):
    if not result["rows"]:
        raise ValueError("no explicit secondary causes")
    writer = csv.DictWriter(
        stream, fieldnames=list(result["rows"][0]), lineterminator="\n"
    )
    writer.writeheader()
    for row in result["rows"]:
        writer.writerow({k: int(v) if type(v) is bool else v for k, v in row.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 96 Sol high sessions"
    )
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    if args.run:
        execute(args.lab, args.root, audit=False)
        assess(args.lab, args.root, audit=False)
    result = assess(args.lab, args.root)
    if args.csv:
        publish(result, sys.stdout)
    else:
        print(
            json.dumps(
                {k: v for k, v in result.items() if k != "rows"},
                indent=2,
                allow_nan=False,
            )
        )


if __name__ == "__main__":
    main()
