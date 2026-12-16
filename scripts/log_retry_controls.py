"""Exhaustively compare empty-page retry bounds with direct filtering of synthetic lines."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from functools import lru_cache
from itertools import combinations_with_replacement, product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# These six strings realize every membership pattern for the three words:
# error implies err, and null can appear independently of either.
_BODIES = ("#", "ERR", "Error", "NULL", "ERR#Null", "Error#Null")
_TERMS = (None, "err", "ERROR", "null", "error|null", "NULL|err")
_REGEX = {word: re.compile(word, re.IGNORECASE) for word in _TERMS if word}
_BEFORE = (None, (0, 2))
_AFTER = (*_BEFORE, (0, 1), (1, 2), (2, 4), (-1, 3), (3, 4))
# Boundaries, interior, outside both windows, and a missing container timestamp.
_TIMES = (None, *range(-2, 6))
_LINES = tuple(product(_BODIES, _TIMES))


def _stamp(seconds):
    return f"2026-01-01T00:00:{10 + seconds:02d}Z"


def _filter(include, exclude, window, body, stamp):
    """Apply filters in sequence. Return the matched, excluded and before-limit counts for one line."""
    if include and not _REGEX[include].search(body):
        return 0, 0, 0
    if exclude and _REGEX[exclude].search(body):
        return 1, 1, 0
    if window and stamp is not None and not window[0] <= stamp <= window[1]:
        return 1, 0, 0
    return 1, 0, 1


def _queries(windows, terms):
    for include, exclude, window in product(terms, terms, windows):
        params = {
            "namespace": "boutique",
            "pod_name": "frontend-synthetic",
            "filter": include,
            "exclude_filter": exclude,
            "start_time": _stamp(window[0]) if window else None,
            "end_time": _stamp(window[1]) if window else None,
            "limit": 1,  # Several matching lines may still be eligible before display.
        }
        yield params, tuple(_filter(include, exclude, window, *line) for line in _LINES)


@lru_cache(maxsize=64)
def _attainable(signatures, max_rows):
    """Equal line contributions are interchangeable in a count, even when a line occurs twice."""
    groups = defaultdict(set)
    for n in range(max_rows + 1):
        for batch in combinations_with_replacement(signatures, n):
            matched = sum(row[0] for row in batch)
            excluded = sum(row[1] for row in batch)
            groups[n, matched, excluded].add(sum(row[2] for row in batch))
    result = {}
    for counts, values in groups.items():
        lo, hi = min(values), max(values)
        if len(values) != hi - lo + 1:
            raise ValueError("non-contiguous synthetic outcomes")
        result[counts] = (lo, hi)
    return result


def _worlds(before, after, max_rows):
    # Only keep lines that would be absent from the first page. Match each
    # against the second query using the very same body and timestamp.
    signatures = {
        (matched, excluded, other[2])
        for (matched, excluded, kept), other in zip(before, after, strict=True)
        if not kept
    }
    return _attainable(tuple(sorted(signatures)), max_rows)


def run(estimate=None, *, quick=False):
    if estimate is None:
        from triage.log_retry_bounds import estimate

    terms = _TERMS[:3] if quick else _TERMS
    max_rows = 2 if quick else 4
    report = {
        "synthetic": True,
        "max_rows": max_rows,
        "line_types": len(_LINES),
        "query_pairs": 0,
        "cases": 0,
        "exact_counts": 0,
        "mismatches": 0,
        "missed_outcomes": 0,
        "loose_bounds": 0,
        "invalid": 0,
    }
    pairs = product(_queries(_BEFORE, terms), _queries(_AFTER, terms))
    for (previous, before), (current, after) in pairs:
        report["query_pairs"] += 1
        for (n, m, x), (lo, hi) in _worlds(before, after, max_rows).items():
            report["cases"] += 1
            report["exact_counts"] += lo == hi
            try:
                got = estimate(previous, current, total=n, matched=m, excluded=x)
            except ValueError:
                got = None
            if (
                not isinstance(got, list)
                or len(got) != 2
                or not all(type(k) is int for k in got)
                or not 0 <= got[0] <= got[1] <= n
            ):
                issue = "invalid"
            elif got[0] > lo or got[1] < hi:
                issue = "missed_outcomes"
            elif got != [lo, hi]:
                issue = "loose_bounds"
            else:
                continue
            report["mismatches"] += 1
            report[issue] += 1
            if "first_mismatch" not in report:
                report["first_mismatch"] = {
                    "pair": report["query_pairs"],
                    "counts": [n, m, x],
                    "expected": [lo, hi],
                    "actual": None if issue == "invalid" else got,
                    "issue": issue,
                }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New JSON summary file")
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error("use a new JSON file")
    report = run()
    try:
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            json.dump(report, stream, sort_keys=True, indent=2)
            stream.write("\n")
    except OSError as exc:
        parser.error(f"cannot create a new output file ({type(exc).__name__})")
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["mismatches"]))


if __name__ == "__main__":
    raise SystemExit(main())
