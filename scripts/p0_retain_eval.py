"""Rebuild joint policy decisions against two independent readings. No narrative publication."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from scripts.p0_retain import (
    BASIC,
    EXTENDED,
    PAGES,
    check_layer,
    execute,
    extracted,
    schedule,
    valid_quote,
)
from scripts.p0_retain_score import evaluate


def references():
    from triage.lifecycle import load_boutique_v4

    names = {c.split("-")[0] for c in PAGES}
    refs = {}
    for scenario in load_boutique_v4():
        name = scenario["id"]
        if name in names:
            answer = scenario["answer"]
            if name in refs or answer.get("also"):
                raise ValueError("expected one cause")
            refs[name] = answer["object"]["name"], answer["mechanism"]
    if refs.keys() != names:
        raise ValueError("incomplete references")
    return refs


def scored(data, claims, support, actions):
    judges, jobs = schedule()
    if (
        [x[:2] for x in claims] != judges
        or [x[:2] for x in support] != judges
        or [x[:3] for x in actions] != jobs
        or data.keys() != PAGES.keys()
    ):
        raise ValueError("incomplete record")
    refs = references()
    readings = {}
    for (c, i, record), (_, _, check) in zip(claims, support, strict=True):
        text = extracted(data[c]["report"], record)
        evidence = (
            {k: check_layer(data[c]["pages"], v, check[k]) for k, v in text.items()}
            if text is not None
            else None
        )
        readings[c, i] = text, evidence
    for c in PAGES:
        target, mechanism = refs[c.split("-")[0]]
        policy = [
            (a, i, row["action"], valid_quote(data[c]["pages"], row))
            for name, a, i, row in actions
            if name == c
        ]
        policy.extend(("fixed_" + move, 0, move, True) for move in EXTENDED)
        for arm, rep, action, valid in sorted(policy):
            if action not in (BASIC if arm in ("A", "B") else EXTENDED):
                raise ValueError("action not available")
            for j in (1, 2):
                txt, evidence = readings[c, j]
                missing = txt is None
                # Reserve empty columns for an invalid interpretation. Never turn
                # a broken reference into an easy negative or discard the actor.
                values = evaluate(
                    txt
                    if txt is not None
                    else {"path": [], "endpoint": "", "mechanism": ""},
                    evidence or {"endpoint": "invalid", "mechanism": "invalid"},
                    action,
                    target,
                    mechanism,
                    valid,
                )
                yield {
                    "case": c,
                    "arm": arm,
                    "rep": rep,
                    "action": action,
                    "reviewer": j,
                    "reading_missing": int(missing),
                    "quote_valid": int(valid) if rep else "",
                    "endpoint_claimed": "" if missing else int(bool(txt["endpoint"])),
                    "mechanism_claimed": "" if missing else int(bool(txt["mechanism"])),
                    **{
                        k + "_review": "" if missing else evidence[k]
                        for k in ("path", "endpoint", "mechanism")
                    },
                    **{k: "" if missing else int(v) for k, v in values.items()},
                }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 44 Astra and 66 Sol sessions"
    )
    args = parser.parse_args()
    if args.run:
        execute(args.root, audit=False)
    rows = list(scored(*execute(args.root)))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
