"""No model calls. Audit replay inputs, map actions to existing labels and report projections."""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import harness_transfer, secondary_review
from scripts.harness_audit import verify_session
from scripts.harness_session import digest, encode, get
from scripts.secondary_review import AUTHORS

# Key includes source, case and original cause position. A same-service extra
# (for example a business rejection) must not erase credit for a separate fault.
BINDINGS = {
    ("FL04", "sol", 2): ("frontend", "cpu", False),
    ("FL04", "sol", 3): ("cartservice", "network", True),
    ("FL04", "astra", 2): ("frontend", "cpu", False),
    ("FL05", "sol", 2): ("currencyservice", "unknown", True),
    ("FL07", "sol", 2): ("frontend", "app", True),
    ("FL07", "sol", 3): ("cartservice", "network", True),
    ("FL08", "sol", 2): ("cartservice", "cpu", False),
    ("FL08", "astra", 2): ("cartservice", "cpu", False),
    ("FL10", "sol", 2): ("shippingservice", "unknown", True),
    ("FL10", "sol", 3): ("paymentservice", "app", True),
}
ZERO = re.compile(r"贡献\s*(?:为\s*)?(?:0(?!\d|[.．]\d)|零)")


def rule(text):
    return bool(ZERO.search(text))


def validate_labels(identity, paper, g):
    expected = {i for (case, author, i) in BINDINGS if (case, author) == identity}
    if expected != set(map(int, paper["secondary"])):
        raise ValueError("unexpected set of secondary items")
    extras = set()
    for slot, item in paper["secondary"].items():
        key = (*identity, int(slot))
        target, mechanism, is_extra = BINDINGS[key]
        obj = item["object"].split("/")[-1]
        if (
            not (obj == target or obj.startswith(target + "-"))
            or item["mechanism"] != mechanism
        ):
            raise ValueError("changed source object or mechanism")
        if is_extra:
            matches = [
                i
                for i, x in enumerate(g["extras"])
                if x["target"] == target
                and x["quote"]
                and (x["quote"] in item["cause"] or item["cause"] in x["quote"])
            ]
            if len(matches) != 1 or matches[0] in extras:
                raise ValueError("ambiguous extra")
            extras.add(matches[0])
        elif (
            sum(
                x["target"] == target and x["expected"] == mechanism and x["ok"]
                for x in g["causes"]
            )
            != 1
        ):
            raise ValueError("unmatched true secondary")
    if expected and len(extras) != len(g["extras"]):
        raise ValueError("unbound extra on a reviewed report")


def labels(lab, papers):
    public = Path(__file__).resolve().parents[1] / "docs" / "CODEX_LIVE_V4_FULL.csv"
    grades = {}
    with public.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["split"] != "learn":
                continue
            c, m = row["case"], row["model"]
            identity = (c, AUTHORS[m])
            g = get(lab / "reviews" / c / "final.json")[m]
            ok = all(cause["ok"] for cause in g["causes"])
            if (
                int(row["extra"]) != len(g["extras"])
                or int(row["passed"]) != int(g["success"])
                or g["success"] != (ok and not g["extras"])
            ):
                raise ValueError("grade inconsistency")
            validate_labels(identity, papers[identity], g)
            grades[identity] = {"success": g["success"], "locations_and_mechanisms": ok}
    if set(grades) != set(papers):
        raise ValueError("incomplete public cross-check")
    return grades


def fixed_rows(papers):
    out = []
    for (case, author, item), (_, _, extra) in BINDINGS.items():
        statement = papers[case, author]["secondary"][str(item)]["explains"]
        for arm, move in {
            "original": False,
            "all": True,
            "rule": rule(statement),
            "oracle": extra,
        }.items():
            for rep in (1, 2):
                out.append(
                    {
                        "case": case,
                        "author": author,
                        "rep": rep,
                        "arm": arm,
                        "item": item,
                        "move": move,
                        "tokens": 0,
                        "seconds": 0.0,
                    }
                )
    return out


def project(grades, rows, arm, rep):
    """For non-triggers keep the old verdict. Invalid actions leave that item untouched."""
    outcome = {}
    chosen = {
        (r["case"], r["author"], r["item"]): r["move"]
        for r in rows
        if r["arm"] == arm and r["rep"] == rep
    }
    if set(chosen) != set(BINDINGS):
        raise ValueError("incomplete projections")
    for key, g in grades.items():
        present = [k for k in chosen if k[:2] == key]
        if not present:
            outcome[key] = g["success"]
            continue
        items_ok = all(bool(chosen[k]) == BINDINGS[k][2] for k in present)
        outcome[key] = items_ok and g["locations_and_mechanisms"]
    gained = [
        f"{c}/{a}"
        for (c, a), v in sorted(outcome.items())
        if v and not grades[c, a]["success"]
    ]
    lost = [
        f"{c}/{a}"
        for (c, a), v in sorted(outcome.items())
        if not v and grades[c, a]["success"]
    ]
    return {
        "passes": sum(outcome.values()),
        "total": len(outcome),
        "gained": gained,
        "lost": lost,
    }


def audited(lab, parent):
    from triage.secondary_score import score

    root = parent / "secondary"
    if not (root / "actions.json").exists():
        raise ValueError("seal actions first")
    fail = RuntimeError("audit cannot create new inputs")
    with (
        patch.object(secondary_review, "call", side_effect=verify_session) as observed,
        patch.object(secondary_review, "put", side_effect=fail),
        patch.object(harness_transfer, "put", side_effect=fail),
    ):
        measured = secondary_review.execute(lab, parent)
        if observed.call_count != 56:
            raise ValueError("incomplete session count")
    papers = secondary_review.inputs(lab)
    grades = labels(lab, papers)
    rows = measured + fixed_rows(papers)
    result = score(rows)
    for arm, stats in result.items():
        stats["projections"] = [project(grades, rows, arm, i) for i in (1, 2)]
    return result


if __name__ == "__main__":
    lab = Path(sys.argv[1]).resolve()
    parent = Path(sys.argv[2]).resolve()
    results = audited(lab, parent)
    print(digest(results))
    for arm, stats in sorted(results.items()):
        print(arm, encode({k: v for k, v in stats.items() if not k.startswith("by_")}))
