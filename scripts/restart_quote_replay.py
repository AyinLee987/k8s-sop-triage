"""Count ambiguous anchors in the fixed paired reviews, without applying edits."""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

from scripts import (
    redecision,
)
from scripts import (
    restart_submission_eval as score,
)
from scripts import (
    restart_submission_trial as trial,
)
from scripts.harness_session import get
from triage import holmes_io, restart_claim, trajectory
from triage import quote_preview as qp
from triage.redecision import require

DEFAULT = score.DEFAULT.with_name("RESTART_QUOTES.csv")
# These are outcome annotations, not selectors. The short 'first container' in
# 2b19584 also leaves spec vs. status order ambiguous.
UNRESOLVED = {
    "c64b7b2": "implicit",
    "2b19584": "order",
    "5445964": "correct",
    "f6a04fe": "correct",
}


def previous(raw):
    messages = holmes_io.evidence_history(raw)
    pending = {k: v for k, v in messages[-1].items() if k != "token_count"}
    note = restart_claim.review(messages[:-1], pending)
    if note:
        return "/" + note["field"].replace(".", "/")
    return None


def locate(report, projected, q, path):
    prior = qp.preview(report, q)
    fields = [(p, s) for p, s in qp.strings(report) if trial.INTEREST.search(s)]
    exact = qp.faithful(prior, fields, [s for owner, s in projected])
    hit = qp.recheck(report, prior) if exact else None
    gated = qp.recheck(report, prior, path=path) if exact and path else None
    return prior, exact, hit, gated


def assess(report, prior, exact, hit, reference):
    # Reference may only enter after the literal search and gate lookup.
    if not reference:
        return "unrated", False, False
    (target,) = qp.preview(report, reference).candidates

    def matches(match):
        return (
            match is not None
            and target.path == match.path
            and target.start <= match.start
            and match.end <= target.end
        )

    contains = any(matches(m) for m in prior.candidates)
    best = qp.recheck(report, prior, path=target.path) if exact else None
    label = (
        "empty"
        if not prior.candidates
        else "projection"
        if not exact
        else "multiple"
        if not hit
        else "aligned"
        if matches(hit)
        else "other"
    )
    return label, contains, matches(best)


def build(root):
    verified = score.build(root)
    score.validate(verified)
    with score.DEFAULT.open(encoding="utf8", newline="") as fp:
        public = list(csv.DictReader(fp))
    require([{k: str(v) for k, v in r.items()} for r in verified] == public)
    reports = dict(redecision._records())
    inputs = trial.inputs()
    rows = []
    for arm in score.ARMS:
        for r in get(root / f"{arm}.json"):
            if r["check"] == "keep":
                continue
            i = r["i"]
            value = r["given"]
            key = score.edit_id(value)
            submitted = verified[i]
            item = inputs[i]
            raw = reports[item["case"]]
            report = trajectory.parse_report(raw)
            note = previous(raw)
            require(bool(note) == bool(submitted["original"]))
            v, exact, hit, gated = locate(
                report, item["pages"]["摘录_对象及原文"], value["quote"], note
            )
            ref = item["phrase"] if submitted["claim"] == "clear" else None
            alignment, inside, upper = assess(report, v, exact, hit, ref)
            slot = arm + str(r["run"] + 1)
            decision = submitted[slot]
            require(key == submitted[slot + "_id"])
            quality = UNRESOLVED[key] if decision == "quote" else decision
            if decision == "quote":
                require(
                    value["issued"] == item["notes"][0]["issued"]
                    and "15 个 Pod" in value["replacement"]
                )
            rows.append(
                {
                    "run": item["case"],
                    "claim": submitted["claim"],
                    "slot": slot,
                    "edit": key,
                    "hits": len(v.candidates),
                    "faithful": int(exact),
                    "unique": int(hit is not None),
                    "old_field_unique": int(gated is not None),
                    "alignment": alignment,
                    "includes_target": int(inside),
                    "oracle_field": int(upper),
                    "qualified": int(decision == "correct" and alignment == "aligned"),
                    "oracle_qualified": int(upper and quality == "correct"),
                }
            )
    return sorted(rows, key=lambda r: (r["run"], r["slot"]))


def totals(rows):
    if len(rows) != 29 or len({(r["run"], r["slot"]) for r in rows}) != len(rows):
        raise ValueError("expected all edit attempts")
    result = Counter()
    for r in rows:
        result[r["alignment"]] += 1
        for k in (
            "hits",
            "faithful",
            "unique",
            "old_field_unique",
            "includes_target",
            "oracle_field",
            "qualified",
            "oracle_qualified",
        ):
            result[k] += int(r[k])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    if args.root:
        rows = build(args.root)
    else:
        with DEFAULT.open(encoding="utf8", newline="") as fp:
            rows = list(csv.DictReader(fp))
    summary = totals(rows)
    if args.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(summary)


if __name__ == "__main__":
    main()
