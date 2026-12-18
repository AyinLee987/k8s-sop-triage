"""Run pending response copies on scripted Holmes cases, before seeing any replies in a batch.

The original response and the actual prepared copy are dispatched in separate
runs. Only fixed fixture requests are supported. No historical actions or model.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_pool_controls as pool
from scripts import tool_intervention as trial
from scripts import tool_recovery as recovery
from triage import dispatch_response, dispatch_review, holmes_io


def _require(ok):
    if not ok:
        raise ValueError("unverified preflight comparison")


def _decide(prefix, adopt, totals, *, known_slice=False):
    """See exactly one prefix. No completion status, action names or later calls."""
    pending = prefix[-1]
    before = deepcopy(prefix)
    model = pool._model(pending)
    review = dispatch_review.plan(prefix, static_checks=True)
    _require(review.state == "ready")
    if known_slice:
        # The synthetic backend is bound to this API independently of its response.
        prepared = dispatch_response.prepare_known_slice(prefix[:-1], model, api_version="discovery.k8s.io/v1")
    else:
        prepared = dispatch_response.prepare(prefix[:-1], model, projections_only=False)
    _require(holmes_io._same_json(model.model_dump(**dispatch_response._WIRE), pending))
    _require(holmes_io._same_json(prefix, before))
    _require(prepared.state in ("unchanged", "ready", "held"))
    available = tuple(n.summary["position"] for n in review.items if n.params is not None)
    if known_slice:
        new = set(prepared.positions) - set(available)
        allowed = {n.summary["position"] for n in review.items if n.summary["reason"] == "address_index"}
        _require(len(new) <= 1 and new <= allowed)
        available = tuple(sorted((*available, *new)))
    _require((prepared.state == "unchanged") == (not available))
    _require(prepared.positions == (available if prepared.state == "ready" else ()))
    totals["batches"] += 1
    totals["calls"] += review.batch_size
    totals["warnings"] += len(review.items)
    totals["repeat_notices"] += sum(item.summary["category"] == "log_repeat" for item in review.items)
    totals["review_only"] += len(review.items) - len(available)
    totals["candidates"] += len(prepared.positions)
    totals["held_batches"] += prepared.state == "held"
    if adopt and prepared.state == "ready":
        totals["edits"] += len(prepared.positions)
        return prepared.message.model_dump(**dispatch_response._WIRE)
    return pending


def _case(execute, turns, adopt, *, known_slice=False):
    stats = Counter(edits=0)
    record, outcome = execute(
        turns, choose=lambda prefix: _decide(prefix, adopt, stats, known_slice=known_slice)
    )
    _require(stats["batches"] == len(turns))
    _require(stats["calls"] == sum(map(len, turns)) == len(record["tool_calls"]))
    _require(bool(outcome["complete_from"]) == (outcome["log"] and outcome["query"]))
    _require(stats["edits"] == (stats["candidates"] if adopt else 0))
    return {**stats, **outcome}


def _study(execute, names, *, compare_schema=False):
    arms = ("original", "adopt", "known_slice") if compare_schema else ("original", "adopt")
    totals = {arm: Counter() for arm in arms}
    cases = {}
    for name in names:
        turns = trial._CASES[name]
        branches = {
            arm: _case(execute, turns, arm != "original", known_slice=arm == "known_slice") for arm in arms
        }
        cases[name] = branches
        prior = branches["original"]["complete_from"]
        for arm, row in branches.items():
            counts = totals[arm]
            ready = row["complete_from"]
            counts["cases"] += 1
            for field in (
                "calls",
                "batches",
                "warnings",
                "repeat_notices",
                "review_only",
                "candidates",
                "held_batches",
                "edits",
                "log",
                "query",
            ):
                counts[field] += row[field]
            counts["blocked"] += len(row["blocked"])
            counts["complete"] += ready is not None
            counts["initially_incomplete"] += prior is None
            counts["recovered"] += prior is None and ready is not None
            counts["lost"] += prior is not None and ready is None
            counts["earlier"] += prior is not None and ready is not None and ready < prior
    return {"summary": totals, "cases": cases}


def reproduce(source, jq, *, compare_schema=False):
    parser = recovery.pinned._load(source)
    stable = recovery._page(parser, trial._LINE)
    changed = recovery._page(parser, trial._LINE.replace("quantity=1", "quantity=2"))
    _require(
        stable == trial._PAGE and changed == stable.replace("quantity=1", "quantity=2") and changed != stable
    )
    normal = trial._backend(source, stable)
    drift = trial._backend(source, changed)

    def shift(number):
        return (drift, changed) if number == 3 else (normal, stable)

    with trial.controls._verified_jq(jq) as run:

        def execute(turns, *, choose):
            return trial._execute(normal, run, turns, choose=choose)

        def shifted(turns, *, choose):
            return trial._execute(normal, run, turns, choose=choose, log_at=shift)

        return {
            "version": 1,
            "synthetic": True,
            "model_calls": 0,
            "holmes_commit": trial.upstream.SHA,
            "jq_version": trial.controls._VERSION,
            "stable": _study(execute, trial._CASES, compare_schema=compare_schema),
            "shifted": _study(shifted, recovery._SHIFT, compare_schema=compare_schema),
        }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--compare-schema", action="store_true", help="Also test a known slice API binding")
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = reproduce(args.source, args.jq, compare_schema=args.compare_schema)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except Exception:  # noqa: BLE001 - unexported fixture details and paths
        cli.exit(2, "Could not verify synthetic preflight runs or output file.\n")
    print(json.dumps({k: report[k]["summary"] for k in ("stable", "shifted")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
