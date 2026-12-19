"""Compare demand for cache evidence against two observed single-change interventions.

An offline ablation on known cases. No writes, operational remediation or cost estimates.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from experiments.business import cart_commit, cart_submission
from triage import cart_submission as check
from triage.redecision import require

POLICIES = ("sign", "anomalies", "claims", "all")


@dataclass(frozen=True)
class Plan:
    read_versions: bool
    effect: str | None
    mechanism: str | None
    confirms_readd: bool
    candidate: str | None


def plan(capture, policy):
    """No schedule, intervention result or outcome label is supplied to the review."""
    require(policy in POLICIES)
    incident = capture.incident
    initial = check.pending(*incident, follow_abstentions=True)
    detail = initial.get("readd") or initial.get("followup")
    if not detail or detail["next_check"] != "quantities":
        return Plan(False, None, None, False, None)
    counts = capture.counts()
    read = policy != "sign" and check.needs_versions(*incident, counts=counts, coverage=policy)
    result = check.pending(
        *incident,
        follow_abstentions=True,
        counts=counts,
        versions=capture.versions() if read else None,
    )
    checked = result.get("readd") or result["followup"]
    effect = checked.get("effect")
    mechanism = checked.get("mechanism")
    if policy == "sign":
        # Deliberately strong, retrospective guess. Never authorize a write
        # or claim a particular cause from a quantity delta.
        candidate = {"excess": "add", "missing": "subtract"}.get(effect)
    else:
        candidate = {"stale_add_write": "add", "cleared_after_order_read": "subtract"}.get(mechanism)
    return Plan(read, effect, mechanism, checked["state"] == "confirmed", candidate)


def _score(plans, indexed):
    totals = Counter()
    for key, decision in plans.items():
        diff = cart_commit._diff(indexed["baseline"][key])
        totals["orders"] += 1
        totals["version_bundles"] += int(decision.read_versions)
        totals["confirmed_readds"] += int(decision.confirms_readd)
        if not diff:
            totals["balanced_explained"] += int(decision.mechanism is not None)
            totals["candidates_on_balanced"] += int(decision.candidate is not None)
            continue
        totals["imbalanced"] += 1
        totals["imbalance_explained"] += int(decision.mechanism is not None)
        totals["detected"] += int(decision.effect == ("excess" if diff > 0 else "missing"))
        # Independent target: only one single change restored balance under
        # the matched input. Never count a double change as a single fix.
        effective = [m for m in ("add", "subtract") if cart_commit._diff(indexed[m][key]) == 0]
        totals["no_unique_single_change"] += int(len(effective) != 1)
        totals["unique_match"] += int(effective == [decision.candidate])
        totals["unselected"] += int(decision.candidate is None)
    return dict(totals)


def compare(trials):
    """Input has passed the pinned four-arm comparison. Pair only after choices freeze."""
    baseline = cart_commit._index(trials["baseline"])
    captures = {k: cart_submission.capture(row) for k, row in baseline.items()}
    decisions = {mode: {k: plan(view, mode) for k, view in captures.items()} for mode in POLICIES}
    indexed = {"baseline": baseline}
    for mode in ("add", "subtract"):
        indexed[mode] = cart_commit._index(trials[mode])
        require(indexed[mode].keys() == baseline.keys())
    return {mode: _score(rows, indexed) for mode, rows in decisions.items()}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", required=True, type=Path)
    args = cli.parse_args()
    print(json.dumps(compare(cart_submission.load_trials(args.source)), sort_keys=True))
