"""Blind fifth-step comparison on certified loopback samples. Emits aggregate counts only."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from secrets import token_hex

from experiments.business import cart_commit, cart_decisions, cart_evidence
from triage import cart_submission as check
from triage import holmes_io, timeline_review
from triage.redecision import require


@dataclass(frozen=True, repr=False)
class Capture:
    """One trusted row and its RPC projection. Read supplements only when requested."""

    incident: tuple
    link: check.Link | None
    _row: dict

    def counts(self):
        require(self.link is not None)
        initial, added = self._row["http"]["added"]
        _, middle, final = self._row["pages"]
        return check.Counts(self.link, True, initial, added, self._row["paid_units"], middle, final)

    def versions(self):
        require(self.link is not None)
        return check.Versions(self.link, True, deepcopy(self._row["cache"]))


def capture(row):
    # Every projection has its own namespace, including the same offset
    # in a later batch. Only the verified input row establishes the join.
    _, task, h = cart_evidence._project(row["rpc"], token_hex(12), token_hex(12))
    task.update(version="cart-timeline-v2", query_limit=4)
    request = timeline_review.conclude(task, h)
    return Capture((task, h, request), check.bind(task, h), deepcopy(row))


def _review(incident, followup, **evidence):
    return check.pending(*incident, follow_abstentions=followup, **evidence)


def compare(samples, *, followup=False):
    """Freeze enrollment on the serial decision. Each report evaluates one disjoint group."""
    group = "followup" if followup else "readd"
    mechanism = "insufficient_evidence" if followup else "readded"
    frozen = []
    for row in samples:
        joined = capture(row)
        incident = joined.incident
        verdict = _review(incident, followup)
        require(verdict["original"]["state"] == "clear")
        require((group in verdict) == (incident[2]["mechanism"] == mechanism))
        frozen.append((joined, verdict))
    totals = Counter()
    for row, (joined, base) in zip(samples, frozen, strict=True):
        truth = cart_evidence._checked(row)
        totals["all"] += 1
        if group not in base:
            totals["outside_" + truth.effect] += 1
            continue
        totals["eligible"] += 1
        position = "submission_step" if followup else "step"
        require(base[group] == {position: 5, "state": "unconfirmed", "next_check": "quantities"})
        totals["rpc_unconfirmed"] += 1
        totals["legacy_" + truth.effect] += 1
        incident = joined.incident
        counts = joined.counts()
        partial = _review(incident, followup, counts=counts)
        complete = _review(incident, followup, counts=counts, versions=joined.versions())
        require(base["original"] == partial["original"] == complete["original"])
        quantity, full = partial[group], complete[group]
        require("mechanism" not in quantity and quantity["balance"] == cart_commit._diff(row))
        require(quantity["effect"] == full["effect"] == truth.effect)
        require(full["mechanism"] == truth.mechanism and full["cache_events"] == list(truth.cache_events))
        if followup:
            require(all("step" not in item[group] for item in (base, partial, complete)))
            totals["counts_" + quantity["effect"]] += 1
            totals["units_" + quantity["effect"]] += abs(quantity["balance"])
        else:
            totals["counts_" + quantity["state"]] += 1
        totals["versions_" + full["state"]] += 1
        totals["checked_" + full["mechanism"]] += 1
    return dict(totals)


def example(*, followup=False):
    """Public observations only, with reconstructed RPC wrappers."""
    cards = cart_decisions.load()
    output = []
    group = "followup" if followup else "readd"
    for i in (1, 3, 4, 5) if followup else (0, 2):
        card = cards[i]
        rpc = cart_decisions.cart_race.returns(*card["lines"][-2:])
        require([r["lines"] for r in rpc if "lines" in r] == card["lines"])
        evidence = {
            "rpc": rpc,
            "http": {"added": card["added"]},
            "pages": card["pages"],
            "paid_units": card["paid"],
            "cache": cart_decisions.expand_cache(card),
        }
        joined = capture(evidence)
        incident = joined.incident
        first = _review(incident, followup)
        counts = joined.counts()
        output.append(
            {
                "original": incident[2]["mechanism"],
                "rpc": first[group],
                "counts": _review(incident, followup, counts=counts)[group],
                "versions": _review(incident, followup, counts=counts, versions=joined.versions())[group],
            }
        )
    return output


def load_trials(source):
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == cart_decisions._ORIGIN)
    data = holmes_io.parse_object(raw.decode("utf8"))
    cart_commit.compare(data)
    return data["trials"]


def run(source, *, followup=False):
    return compare(load_trials(source)["baseline"]["samples"], followup=followup)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path)
    mode.add_argument("--example", action="store_true")
    cli.add_argument("--followup", action="store_true", help="Review accepted abstentions only")
    args = cli.parse_args()
    result = example(followup=args.followup) if args.example else run(args.source, followup=args.followup)
    print(json.dumps(result, sort_keys=True))
