"""Audit exclusion risks using only the fixed learning set. Never run any historical expression."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import cart_exclusion_review, holmes_io, trajectory


def audit(raw, *, include_retry=False):
    result = cart_exclusion_review.audit(raw, trajectory.review(raw), include_retry=include_retry)
    if result is None:
        raise ValueError("unverified chronology")
    return result


def reproduce(*, include_retry=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("expected full FL set")
    states, results = Counter(), []
    for p in paths:
        counts, rows = audit(holmes_io.read_response(p), include_retry=include_retry)
        states.update(counts)
        results.extend({"run": p.stem, **r} for r in rows)
    report = {
        "version": 2 if include_retry else 1,
        "summary": {
            "runs": len(paths),
            "scoped_frontend_calls": sum(states.values()),
            "states": dict(sorted(states.items())),
            "runs_with_risk": len({r["run"] for r in results}),
            "ping_overlap": sum(r["ping_overlap"] for r in results),
            "linked_pages_with_counts": sum("reply" in r for r in results),
            "with_unpaired": sum("unpaired" in r.get("reply", {}) for r in results),
        },
        "observations": results,
    }
    if include_retry:
        report["summary"]["after_reply"] = dict(
            sorted(Counter(row["retry"]["action"] for row in results if "retry" in row).items())
        )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--retry", action="store_true", help="check a narrower exclusion without running a query"
    )
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("choose an unused filename")
        report = reproduce(include_retry=True) if args.retry else reproduce()
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        parser.exit(2, "Cannot verify frontend exclusions or write the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
