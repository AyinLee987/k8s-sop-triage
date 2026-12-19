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


def compare(samples):
    """Caller has verified a complete batch. Select on the serial decision alone."""
    frozen = []
    for row in samples:
        joined = capture(row)
        incident = joined.incident
        verdict = check.pending(*incident)
        require(verdict["original"]["state"] == "clear")
        require(("readd" in verdict) == (incident[2]["mechanism"] == "readded"))
        frozen.append((joined, verdict))
    totals = Counter()
    for row, (joined, base) in zip(samples, frozen, strict=True):
        truth = cart_evidence._checked(row)
        totals["all"] += 1
        if "readd" not in base:
            totals["outside_" + truth.effect] += 1
            continue
        totals["eligible"] += 1
        require(base["readd"] == {"step": 5, "state": "unconfirmed", "next_check": "quantities"})
        totals["rpc_unconfirmed"] += 1
        totals["legacy_" + truth.effect] += 1
        incident = joined.incident
        counts, versions = joined.counts(), joined.versions()
        partial = check.pending(*incident, counts=counts)
        complete = check.pending(*incident, counts=counts, versions=versions)
        require(base["original"] == partial["original"] == complete["original"])
        quantity, full = partial["readd"], complete["readd"]
        require("mechanism" not in quantity and quantity["balance"] == cart_commit._diff(row))
        require(full["mechanism"] == truth.mechanism and full["cache_events"] == list(truth.cache_events))
        totals["counts_" + quantity["state"]] += 1
        totals["versions_" + full["state"]] += 1
        totals["checked_" + full["mechanism"]] += 1
    return dict(totals)


def example():
    """Two recorded K orders from the public extract, with reconstructed RPC wrappers."""
    cards = cart_decisions.load()
    output = []
    for i in (0, 2):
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
        first = check.pending(*incident)
        request = incident[2]
        counts, versions = joined.counts(), joined.versions()
        output.append(
            {
                "original": request["mechanism"],
                "rpc": first["readd"],
                "counts": check.pending(*incident, counts=counts)["readd"],
                "versions": check.pending(*incident, counts=counts, versions=versions)["readd"],
            }
        )
    return output


def run(source):
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == cart_decisions._ORIGIN)
    data = holmes_io.parse_object(raw.decode("utf8"))
    cart_commit.compare(data)
    return compare(data["trials"]["baseline"]["samples"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path)
    mode.add_argument("--example", action="store_true")
    args = cli.parse_args()
    print(json.dumps(example() if args.example else run(args.source), sort_keys=True))
