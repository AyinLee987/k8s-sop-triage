"""Blind fifth-step comparison on certified loopback samples. Emits aggregate counts only."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from experiments.business import cart_commit, cart_decisions, cart_evidence
from triage import cart_submission as check
from triage import holmes_io, timeline_review
from triage.redecision import require


def _episode(rpc, index):
    """Assign stable per-episode identities before looking at quantities or versions."""
    session, order = f"{1000 + 2 * index:024x}", f"{1001 + 2 * index:024x}"
    _, task, h = cart_evidence._project(rpc, session, order)
    task.update(version="cart-timeline-v2", query_limit=4)
    request = timeline_review.conclude(task, h)
    return task, h, request


def _receipts(row, task, request):
    # The trusted source joins the four views inside one already verified
    # record. The synthetic IDs preserve that join, they do not prove it.
    link = check.Link(task["session"], request["paid"], task["as_of"], f"{9:024x}", f"{10:024x}")
    initial, added = row["http"]["added"]
    _, middle, final = row["pages"]
    return (
        check.Counts(link, True, initial, added, row["paid_units"], middle, final),
        check.Versions(link, True, deepcopy(row["cache"])),
    )


def compare(samples):
    """Caller has verified a complete batch. Select on the serial decision alone."""
    frozen = []
    for i, row in enumerate(samples):
        incident = _episode(row["rpc"], i)
        verdict = check.pending(*incident)
        require(verdict["original"]["state"] == "clear")
        require(("readd" in verdict) == (incident[2]["mechanism"] == "readded"))
        frozen.append((incident, verdict))
    totals = Counter()
    for row, (incident, base) in zip(samples, frozen, strict=True):
        truth = cart_evidence._checked(row)
        totals["all"] += 1
        if "readd" not in base:
            totals["outside_" + truth.effect] += 1
            continue
        totals["eligible"] += 1
        require(base["readd"] == {"step": 5, "state": "unconfirmed", "next_check": "quantities"})
        totals["rpc_unconfirmed"] += 1
        totals["legacy_" + truth.effect] += 1
        task, _, request = incident
        counts, versions = _receipts(row, task, request)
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
        incident = _episode(rpc, i)
        first = check.pending(*incident)
        task, _, request = incident
        evidence = {
            "http": {"added": card["added"]},
            "pages": card["pages"],
            "paid_units": card["paid"],
            "cache": cart_decisions.expand_cache(card),
        }
        counts, versions = _receipts(evidence, task, request)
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
