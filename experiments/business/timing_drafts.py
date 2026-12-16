"""Locate premature Charge conclusions using the same receipts the original rule saw."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import timing_coach as coach
from . import timing_pairs as pairs
from . import timing_pairs_review as replay
from . import timing_review as single

ORDERS = ("client_first", "server_first")


@dataclass(frozen=True)
class Draft:
    receipts: tuple
    proposal: str | None
    check: coach.Check


def propose(ticket, initial, query, order):
    receipts = [(ticket, "initial", initial)]

    def read(page):
        values = query(page)
        receipts.append((ticket, page, values))
        return values

    proposal = single.investigate(initial, read, order)["decision"]
    return Draft(tuple(receipts), proposal, coach.review(ticket, receipts, proposal))


def _inspect(ticket, initial, query):
    return {order: propose(ticket, initial, query, order) for order in ORDERS}


def freeze(run, policy):
    if run.is_symlink():
        raise ValueError("run must be a directory")
    observed, decisions = replay._predict(run / "tasks", policy)
    rows, summary, trace = replay.verify(run / "local", observed)
    if trace is not None:
        single._native(trace, rows, summary)
    return decisions, summary, {k: v["target"] for k, v in rows.items()}


def audit(run):
    decisions, summary, targets = freeze(run, _inspect)
    groups = {}
    for order in ORDERS:
        checks, suggestions, submissions = {}, Counter(), Counter()
        for ticket, plans in decisions.items():
            draft = plans[order]
            status = draft.check.status
            checks.setdefault(status, Counter())[pairs.outcome(draft.proposal, targets[ticket])] += 1
            if draft.check.next_page is not None:
                suggestions[draft.check.next_page] += 1
            if status == "premature":
                submissions[len(draft.receipts) - 1] += 1
        groups[order] = {
            "checks": checks,
            "suggestions": suggestions,
            "premature_after_queries": {str(k): v for k, v in sorted(submissions.items())},
        }
    return {"summary": summary, "plans": groups}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(audit(parser.parse_args().run), indent=2))
