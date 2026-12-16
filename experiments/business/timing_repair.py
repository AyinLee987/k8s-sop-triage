"""Branch at the original Charge submission. Compare extra evidence under fixed page budgets."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import timing_coach as coach
from . import timing_drafts as drafts
from . import timing_pairs as pairs

# Selection, maximum extra pages, abstain unless uniquely supported.
POLICIES = {
    "reuse": ("advice", 0, False),
    "reuse_strict": ("advice", 0, True),
    "client_once": ("client", 1, False),
    "server_once": ("server", 1, False),
    "advice_once": ("advice", 1, False),
    "advice_once_strict": ("advice", 1, True),
    "advice_twice": ("advice", 2, False),
    "advice_full": ("advice", 3, True),
}


@dataclass(frozen=True)
class Branch:
    decision: str | None
    added: tuple[str, ...]
    ambiguous_submission: bool


def branch(ticket, original, query, policy):
    """Read no additional pages until after the old submit, and never use a future answer."""
    receipts = list(original.receipts)
    draft = original.proposal
    check = coach.review(ticket, receipts, draft)
    if policy == "original":
        return Branch(draft, (), check.status == "premature")
    preferred, limit, strict = POLICIES[policy]
    added = []
    for _ in range(limit):
        if check.next_page is None:
            break
        if preferred == "advice":
            page = check.next_page
        else:
            # Prefer the fixed side, skipping pages that are already in the prefix.
            valid = coach.available({name for _, name, _ in receipts})
            page = preferred if preferred in valid else valid[0]
        receipts.append((ticket, page, query(page)))
        added.append(page)
        check = coach.review(ticket, receipts, draft)
    keep = not strict and check.status == "premature"
    # Retention is explicitly measured. A later contradiction never preserves an old guess.
    return Branch(draft if keep else check.unique, tuple(added), keep)


def compare(ticket, initial, query):
    branches = {}
    for order in drafts.ORDERS:
        original = drafts.propose(ticket, initial, query, order)
        branches[order] = {
            "queries": len(original.receipts) - 1,
            "plans": {policy: branch(ticket, original, query, policy) for policy in ("original", *POLICIES)},
        }
    return branches


def _score(decisions, targets, order, policy):
    outcomes = Counter(exact=0, partial=0, wrong=0, abstained=0)
    changes = Counter(
        partial_to_exact=0,
        abstained_to_exact=0,
        wrong_to_exact=0,
        exact_to_abstained=0,
        exact_to_partial=0,
        exact_to_wrong=0,
    )
    total = extra = ambiguous = 0
    pages = Counter()
    for ticket, result in decisions.items():
        base = result[order]["plans"]["original"]
        arm = result[order]["plans"][policy]
        old, new = (pairs.outcome(b.decision, targets[ticket]) for b in (base, arm))
        outcomes[new] += 1
        if (old == "exact") != (new == "exact"):
            changes[f"{old}_to_{new}"] += 1
        ambiguous += int(arm.ambiguous_submission)
        total += result[order]["queries"] + len(arm.added)
        extra += len(arm.added)
        pages.update(arm.added)
    return {
        "outcomes": outcomes,
        "changes": changes,
        "ambiguous_submissions": ambiguous,
        "queries": total,
        "extra": extra,
        "pages": pages,
    }


def _paired(decisions, targets, order, fixed):
    counts = Counter(both=0, neither=0, advice_only=0, fixed_only=0, different_page=0)
    for ticket, result in decisions.items():
        plans = result[order]["plans"]
        a, b = plans["advice_once"], plans[fixed]
        if len(a.added) != len(b.added):
            raise ValueError("different extra query budgets")
        counts["different_page"] += int(a.added != b.added)
        key = {
            (True, True): "both",
            (False, False): "neither",
            (True, False): "advice_only",
            (False, True): "fixed_only",
        }[a.decision == targets[ticket], b.decision == targets[ticket]]
        counts[key] += 1
    return counts


def audit(run):
    decisions, summary, targets = drafts.freeze(run, compare)
    return {
        "summary": summary,
        "one_page_comparison": {
            order: {
                fixed: _paired(decisions, targets, order, fixed) for fixed in ("client_once", "server_once")
            }
            for order in drafts.ORDERS
        },
        "plans": {
            order: {policy: _score(decisions, targets, order, policy) for policy in ("original", *POLICIES)}
            for order in drafts.ORDERS
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(audit(parser.parse_args().run), indent=2))
