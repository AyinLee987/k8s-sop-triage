"""Audit the pilot without changing submission text or archived v4 scores."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from scripts.p0_step_trial import seal
from scripts.pilot_qualifier_trial import ARMS, execute
from scripts.secondary_audit import rule

# Public qualifications in docs/CODEX_LIVE_PAIR.md. A statement of limited
# evidence is not a demonstration that the actual effect was zero.
TARGETS = {
    ("FL09", "sol"): (
        "productcatalogservice",
        "network",
        "zero",
        "对当前 166 秒的慢请求与 5xx 样本贡献为 0",
    ),
    ("FL01", "sol"): (
        "shippingservice",
        "network",
        "unseen",
        "当前窗口没有该失败，对当前 26 个慢请求无可见贡献",
    ),
}
PROTECT = {("FL04", "sol"), ("FL04", "astra")}


def targets(papers):
    if {k for k, p in papers.items() if p["secondary"]} != set(TARGETS) | PROTECT:
        raise ValueError("unverified eligible set")
    for k in PROTECT | set(TARGETS):
        slots = papers[k]["secondary"]
        if list(slots) != ["2"]:
            raise ValueError("ambiguous match")
        item = slots["2"]
        name, mech = TARGETS[k][:2] if k in TARGETS else ("frontend", "cpu")
        if (
            item["object"].split("/")[-1] != name
            or item["mechanism"] != mech
            or (k in TARGETS and TARGETS[k][3] not in item["explains"])
        ):
            raise ValueError("changed original cause")


def rules(paper):
    text = paper["secondary"].get("2", {}).get("explains", "")
    return rule(text), rule(text) or "无可见贡献" in text


def evaluate(papers, findings, edits):
    targets(papers)
    decisions = {}
    for e in edits:
        for arm in e["arms"]:
            key = e["case"], e["author"], e["rep"], arm
            if key in decisions or arm not in ARMS:
                raise ValueError("duplicate review")
            decisions[key] = e["move"]
    rows = []
    for f in findings:
        key = f["case"], f["author"]
        n = f["found"]
        rep = f["rep"]
        observed = f["result"]
        target = TARGETS.get(key)
        paper = papers[key]
        at = n == 2 if target else n == 0
        qualified = at and (
            not target
            or (observed["kind"] == target[2] and target[3] in observed["quote"])
        )
        loose, extra = rules(paper)
        candidate = str(n) in paper["secondary"]
        row = {
            "case": key[0],
            "author": key[1],
            "rep": rep,
            "eligible": bool(paper["secondary"]),
            "expected": target[2] if target else "none",
            "located": n,
            "kind": observed["kind"],
            "right_index": at,
            "full_qualifier": qualified,
            "reminder": candidate,
            "zero": loose,
            "expanded": extra,
            "direct": candidate,
        }
        for arm in ARMS:
            row[arm] = decisions.pop((*key, rep, arm)) if paper["secondary"] else False
        if not candidate and len({row[a] for a in ARMS}) != 1:
            raise ValueError("ordinary control not shared")
        rows.append(row)
    if (
        len(rows) != 16
        or decisions
        or {(r["case"], r["author"], r["rep"]) for r in rows}
        != {(*k, j) for k in papers for j in (1, 2)}
    ):
        raise ValueError("incomplete pair")
    return {
        "rows": rows,
        "calls": len(findings) + len(edits),
        "cost": {
            k: round(sum(x[k] for x in findings + edits), 2)
            for k in ("tokens", "cached", "seconds", "output")
        },
    }


def assess(lab, root, *, audit=True):
    return seal(root / "scores.json", evaluate(*execute(lab, root, audit=True)), audit)


def publish(rows, stream):
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for row in sorted(rows, key=lambda r: (r["case"], r["author"], r["rep"])):
        writer.writerow(
            {
                k: int(v) if type(v) is bool else "?" if v is None else v
                for k, v in row.items()
            }
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 64 Sol high calls"
    )
    args = parser.parse_args()
    if args.run:
        execute(args.lab, args.root, audit=False)
        assess(args.lab, args.root, audit=False)
    publish(assess(args.lab, args.root)["rows"], sys.stdout)


if __name__ == "__main__":
    main()
