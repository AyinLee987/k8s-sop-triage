"""Score two hypothetical timing claims per order, withholding unavailable marker offsets."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path

from triage.checkout_bounds import from_nested_spans, review_duration

from . import checkout_spans as spans

_VARIANTS = {"sdk": (), "receivers": (0, 1), "clients": (2, 3), "both": (0, 1, 2, 3)}
_FIELDS = ("conversion_tail_ns", "charge_lead_ns", "after_conversion_client_ns", "before_charge_client_ns")


def _observations(row):
    measured = spans.compare(row)
    fx_start, fx_in, fx_out, fx_done, pay_start, pay_in, pay_out, pay_done = row[9:]
    sdk = {
        "client_gap_ns": measured["sdk_client_ns"],
        "conversion_rpc_ns": fx_done - fx_start,
        "conversion_server_ns": fx_out - fx_in,
        "charge_rpc_ns": pay_done - pay_start,
        "charge_server_ns": pay_out - pay_in,
    }
    offsets = {k: measured[k] for k in _FIELDS}
    claims = (measured["sdk_gap_ns"] >= spans._CUTOFF_NS, measured["sdk_client_ns"] >= spans._CUTOFF_NS)
    return sdk, offsets, claims


def review(row, variant):
    sdk, offsets, claims = _observations(row)
    visible = {_FIELDS[i]: offsets[_FIELDS[i]] for i in _VARIANTS[variant]}
    bounds = from_nested_spans(**sdk, **visible)
    intervals = (bounds.conversion_to_charge, bounds.between_clients)
    return tuple(
        (claim, review_duration(interval, claimed_at_least=claim, cutoff_ns=spans._CUTOFF_NS))
        for interval, claim in zip(intervals, claims, strict=True)
    )


def score(rows):
    if type(rows) is not list or len(rows) != 25:
        raise ValueError("expected one panel of paired orders")
    frozen = {k: [review(row, k) for row in rows] for k in _VARIANTS}
    return _counts(frozen, rows)


def _counts(frozen, rows):
    truth = [(row[5] - row[2] >= spans._CUTOFF_NS, row[4] - row[3] >= spans._CUTOFF_NS) for row in rows]
    out = {}
    for variant, judgments in frozen.items():
        counts = Counter()
        for decisions, target in zip(judgments, truth, strict=True):
            for (claim, action), expected in zip(decisions, target, strict=True):
                before = "right" if claim == expected else "wrong"
                counts[before + "_" + action] += 1
        out[variant] = {
            k + "_" + a: counts[k + "_" + a] for k in ("right", "wrong") for a in ("keep", "correct", "hold")
        }
    return out


def run(source):
    panel = spans.run(source)
    return {**panel, "claim_review": score(panel["offsets_ns"])}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        result = run(args.source)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        cli.exit(2, "Could not verify matched checkout claims with pinned offline sources.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
