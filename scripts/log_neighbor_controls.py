"""Check log-window expansions against sorted synthetic rows, without logs or clock access."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from itertools import combinations_with_replacement, product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import log_neighbors

_LEFT = 1_700_000_000_000
_RIGHT = _LEFT + 1000
# Sample both extremes of each finite bucket. The last bucket is unbounded:
# 60001 is only a witness outside every tested expansion, never a suggested width.
_DISTANCES = (1, 100, 101, 1000, 1001, 5000, 5001, 30000, 30001, 60001)
_WIDTHS = (0, 1, 99, 100, 101, 999, 1000, 1001, 4999, 5000, 5001, 29999, 30000, 30001, 60000)


def _nearest(stamps):
    distances = [min(abs(t - _LEFT), abs(t - _RIGHT)) for t in stamps]
    best = min(distances)
    return {t for t, d in zip(stamps, distances, strict=True) if d == best}


def _seen(batch, before, after, limit):
    stamps, nearest = batch
    eligible = sorted(t for t in stamps if _LEFT - before <= t <= _RIGHT + after)
    return any(t in nearest for t in eligible[-limit:])


def _groups(max_rows):
    # Construct the intended bucket identities separately from the implementation.
    points = [anchor + sign * d for anchor, sign in ((_LEFT, -1), (_RIGHT, 1)) for d in _DISTANCES]
    groups = defaultdict(list)
    for size in range(1, max_rows + 1):
        for ids in combinations_with_replacement(range(len(points)), size):
            stamps = tuple(points[i] for i in ids)
            buckets = [0] * 10
            for i in ids:
                buckets[i // 2] += 1
            groups[tuple(buckets)].append((stamps, _nearest(stamps)))
    return groups


def _first_safe(batches, limit, quantum):
    # Membership changes only at the first representable width reaching a sampled row.
    widths = sorted({((d + quantum - 1) // quantum) * quantum for d in _DISTANCES if d <= 30000})
    for width in widths:
        for before, after in ((width, 0), (0, width)):
            if all(_seen(batch, before, after, limit) for batch in batches):
                return {"before_ms": before, "after_ms": after}
    return None


def _check_counts(summary, batches, widths, result):
    for before, after in product(widths, repeat=2):
        left, right = _LEFT - before, _RIGHT + after
        counts = [sum(left <= t <= right for t in stamps) for stamps, _ in batches]
        lo, hi = min(counts), max(counts)
        got = log_neighbors.eligible(summary, before_ms=before, after_ms=after)
        result["bounds_checks"] += 1
        if not isinstance(got, list) or len(got) != 2 or not all(type(n) is int for n in got):
            result["invalid_bounds"] += 1
        elif got[0] > lo or got[1] < hi:
            result["missed_counts"] += 1
        elif got != [lo, hi]:
            result["loose_bounds"] += 1


def _check_plan(summary, batches, limit, quantum, stats):
    expected = _first_safe(batches, limit, quantum)
    got = log_neighbors.suggest(summary, limit=limit, quantum_ms=quantum)
    stats["decisions"] += 1
    if got is None:
        stats["abstentions"] += 1
        stats["missed_suggestions"] += expected is not None
        return
    if (
        not isinstance(got, dict)
        or got.keys() != {"before_ms", "after_ms"}
        or any(type(v) is not int or not 0 <= v <= 30000 or v % quantum for v in got.values())
        or sum(v > 0 for v in got.values()) != 1
    ):
        stats["invalid_suggestions"] += 1
        return
    before, after = got["before_ms"], got["after_ms"]
    stats["before" if before else "after"] += 1
    stats["unexpected_suggestions"] += got != expected
    for batch in batches:
        stats["display_checks"] += 1
        stats["missed_nearest"] += not _seen(batch, before, after, limit)


def run(*, quick=False):
    max_rows = 2 if quick else 4
    widths = (0, 1, 100, 101, 1000, 1001, 5000, 5001, 30000, 30001) if quick else _WIDTHS
    groups = _groups(max_rows)
    report = {
        "synthetic": True,
        "max_rows": max_rows,
        "summaries": len(groups),
        "batches": 0,
        "summary_mismatches": 0,
        "bounds_checks": 0,
        "invalid_bounds": 0,
        "missed_counts": 0,
        "loose_bounds": 0,
        "plans": [
            {
                "quantum_ms": q,
                "decisions": 0,
                "before": 0,
                "after": 0,
                "abstentions": 0,
                "invalid_suggestions": 0,
                "missed_suggestions": 0,
                "unexpected_suggestions": 0,
                "display_checks": 0,
                "missed_nearest": 0,
            }
            for q in (1, 1000)
        ],
    }
    for counts, batches in groups.items():
        summary = {"before": list(counts[:5]), "after": list(counts[5:])}
        for stamps, _ in batches:
            actual = log_neighbors.summarize(
                list(stamps), left_ms=_LEFT, right_ms=_RIGHT, expected=len(stamps)
            )
            report["batches"] += 1
            report["summary_mismatches"] += actual != summary
        _check_counts(summary, batches, widths, report)
        for stats in report["plans"]:
            for limit in range(1, max_rows + 1):
                _check_plan(summary, batches, limit, stats["quantum_ms"], stats)
    report["failures"] = sum(
        report[k] for k in ("summary_mismatches", "invalid_bounds", "missed_counts", "loose_bounds")
    ) + sum(
        s[k]
        for s in report["plans"]
        for k in ("invalid_suggestions", "missed_suggestions", "unexpected_suggestions", "missed_nearest")
    )
    return report


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", required=True, type=Path, help="New synthetic results file")
    args = cli.parse_args(argv)
    if args.out.exists():
        cli.error("use a new output file")
    report = run()
    try:
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            json.dump(report, stream, sort_keys=True, indent=2)
            stream.write("\n")
    except OSError as exc:
        cli.error(f"cannot write a new report ({type(exc).__name__})")
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
