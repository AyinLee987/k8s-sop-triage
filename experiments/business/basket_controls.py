"""Run fixed control policies on all captured basket and visibility combinations."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from triage import basket_review as reviewer
from triage.holmes_io import read_response
from triage.journey_evidence import common

from .basket_cases import compose
from .basket_score import summarize
from .lab import _write

SEED = 835729
POLICIES = ("adaptive", "no_redirect", "items_prove_add", "amount_first", "duplicate", "early")


def _investigate(sources, lookup, policy):
    """The controller receives the menu and only the pages it actually requests."""
    if policy not in POLICIES:
        raise ValueError("unknown policy")
    rows = []
    for step in range(reviewer.BUDGET):
        state = reviewer.state(sources, rows)
        op = state.cost().next_op
        if not op or policy == "early" and step == 1:
            break
        if policy == "amount_first" and step > 0:
            seen = {r["op"] for r in rows}
            op = next(x for x in ("charge", "order", "before", "write") if x in sources and x not in seen)
        if policy == "duplicate" and step == 1:
            op = "http"
        rows.append({"op": op, "reply": lookup(op)})
    state = reviewer.state(sources, rows)
    answer = [state.target, *common(state.groups[0])]
    if policy == "no_redirect":
        answer[1] = "POST"
    elif policy == "items_prove_add" and answer[3] is not None and answer[3][0] > 0:
        answer[2] = True
    return rows, answer


def run(capture):
    tasks, pages, key = compose(capture, SEED, exhaustive=True)
    proof_cost = Counter(min(map(len, k["proofs"])) for k in key.values())
    report = {
        "schema": "basket-controls-v1",
        "seed": SEED,
        "combinations": len(tasks),
        "min_proof": {str(k): v for k, v in sorted(proof_cost.items())},
        "policies": {},
    }
    for policy in POLICIES:
        histories, answers = {}, {}
        for ticket, task in tasks.items():
            histories[ticket], answers[ticket] = _investigate(
                task["sources"], pages[ticket].__getitem__, policy
            )
        records = reviewer.compare(tasks, pages, histories, answers)
        summary, details = summarize(records, key)
        # Flag opportunity changes separately from actually unsupported submissions.
        at_risk = [t for t, r in records.items() if r["diagnostic"]["lost_guarantee"] is not None]
        summary["at_risk"] = len(at_risk)
        summary["passed_despite_risk"] = sum(details[t]["original"]["accepted"] for t in at_risk)
        summary["extra_page_reads"] = sum(
            len(
                {r["op"] for r in session["recovery"]["added"]} - {r["op"] for r in session["original"]["rows"]}
            )
            for session in records.values()
        )
        report["policies"][policy] = summary
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--capture", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    _write(args.out, run(read_response(args.capture)))


if __name__ == "__main__":
    main()
