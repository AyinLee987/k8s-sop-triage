"""Compare the risk of moving a refusal out of a checkout latency explanation.

Only anonymous pages from the isolated four-order experiment are accepted.
There are no model calls, cluster operations, or edits to reports.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from experiments.business import refusal_analysis as lab
from triage import holmes_io, refusal_review


def _choices(rows, controls):
    base = lab._http(rows)

    def run(policy, **options):
        read = lab._reader(rows, controls)
        pages = []

        def counted(key):
            pages.append(key)
            return read(key)

        return policy(base, counted, **options), pages

    full, controls_full = run(lab.investigate)
    first, controls_first = run(lab.investigate, budget=1)
    limited, controls_limited = run(refusal_review.review_scope)
    if limited["queries"] != controls_limited:
        raise ValueError("inconsistent comparison reads")
    # A policy can propose separating this failure from the explanation of
    # other orders' latency. The failure still belongs in the incident record.
    return {
        "hold_all": (False, []),
        "display_rule": (lab._scope(rows), []),
        "single_change": (bool(first and first[0]["effect"] == "still_slow"), controls_first),
        "identify_mechanism": (bool(full and full[-1]["verdict"] == "other_only"), controls_full),
        "slot_first": (limited["decision"] == "separate", controls_limited),
    }


def _summary(choices):
    reads = Counter(k for _, _, pages in choices for k in pages)
    return {
        "separate_independent": sum(move and independent for move, independent, _ in choices),
        "separate_shared": sum(move and not independent for move, independent, _ in choices),
        "hold_independent": sum(not move and independent for move, independent, _ in choices),
        "hold_shared": sum(not move and not independent for move, independent, _ in choices),
        "page_reads": sum(reads.values()),
        "slot_reads": reads["slot"],
        "comparison_reads": sum(reads.values()) - reads["slot"],
    }


def compare(data):
    """Run choices before joining intervention labels. Keep only aggregate counts."""
    lab._check(data)
    frozen = []
    for block in data["trials"]:
        for arm in lab.EXPECTED:
            decisions = _choices(block[arm], lab._controls(block, arm))
            frozen.append((arm, decisions))
    return {
        "version": 1,
        "revision": data["revision"],
        "orders": data["orders"],
        "blocks": len(data["trials"]),
        "tasks": len(frozen),
        "model_calls": 0,
        "policies": {
            name: _summary(
                [
                    (decisions[name][0], lab.EXPECTED[arm] == "other_only", decisions[name][1])
                    for arm, decisions in frozen
                ]
            )
            for name in frozen[0][1]
        },
        "scope_disagreements": sum(
            decisions["slot_first"][0] != decisions["identify_mechanism"][0] for _, decisions in frozen
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output file")
    try:
        report = compare(holmes_io.read_response(args.input))
        content = json.dumps(report, indent=2, allow_nan=False, sort_keys=True) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(content)
    except (ValueError, TypeError, KeyError, IndexError, OSError, RecursionError):
        parser.exit(2, "Cannot verify synthetic refusal controls or write the summary.\n")
    print(json.dumps(report["policies"]["slot_first"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
