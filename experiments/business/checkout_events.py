"""Review SDK-only timing claims, withholding the fixture clock until scoring."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from triage.checkout_bounds import review_duration
from triage.checkout_events import intervals

from . import checkout_context as context
from . import checkout_review as lab
from .checkout_gap import _CUTOFF_NS, _WAIT_NS


def review(trace, variant):
    """Eight span endpoints and four SDK events. No lab clock readings."""
    if type(trace) is not list or len(trace) != 12 or variant not in lab._VARIANTS:
        raise ValueError("expected one paired SDK observation")
    f0, f1, f2, f3, p0, p1, p2, p3, a, b, c, d = trace
    receivers = variant in ("receivers", "both")
    clients = variant in ("clients", "both")
    bounds = intervals(
        conversion_client=(f0, f3),
        conversion_server=(f1, f2),
        charge_client=(p0, p3),
        charge_server=(p1, p2),
        conversion_ready_ns=a if receivers else None,
        charge_received_ns=d if receivers else None,
        checkout_converted_ns=b if clients else None,
        checkout_charging_ns=c if clients else None,
    )
    output = []
    for printed, interval in ((p1 - f2, bounds.conversion_to_charge), (p0 - f3, bounds.between_clients)):
        claim = printed >= _CUTOFF_NS
        output.append((claim, review_duration(interval, claimed_at_least=claim, cutoff_ns=_CUTOFF_NS)))
    return tuple(output)


def summarize(rows):
    if type(rows) is not list or len(rows) != 25 or any(type(r) is not list or len(r) != 21 for r in rows):
        raise ValueError("expected 25 complete observations")
    traces = [r[9:] for r in rows]
    frozen = {k: [review(t, k) for t in traces] for k in lab._VARIANTS}
    # Only the scorer checks agreement with independent fixture readings.
    for row in rows:
        lab.spans.compare(row[:17])
        if any(type(t) is not int for t in row[17:]) or row[17:] != row[2:6]:
            raise ValueError("SDK marker and order observation disagree")
    return lab._counts(frozen, rows)


def run(source):
    rows = context._run(source, True, "TestCheckoutEvents")
    return {
        "revision": context.upstream.REVISION,
        "in_memory_dependencies": True,
        "forwarded": True,
        "wait_ns": _WAIT_NS,
        "cutoff_ns": _CUTOFF_NS,
        "warmup": 3,
        "offsets_ns": rows,
        "claim_review": summarize(rows),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        result = run(args.source)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        cli.exit(2, "Could not verify checkout SDK markers with pinned offline sources.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
