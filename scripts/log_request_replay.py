"""Count unique frontend witnesses preserved by the three cited second screens."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_excerpt_replay as excerpt
from scripts import log_second_page_replay as source
from scripts import trajectory_cost
from triage import holmes_io, log_excerpt, log_second_page, retained_requests

KINDS = ("completed", "slow", "slow_checkout", "failed", "paired")


def witnesses(requests, visible):
    """Require an original same-page witness, then deduplicate within one investigation."""
    found = {kind: set() for kind in KINDS}
    for item in requests:
        if not any((item.page, i) in visible for i in item.done):
            continue
        found["completed"].add(item.number)
        if item.ms >= 180:
            found["slow"].add(item.number)
            if item.checkout:
                found["slow_checkout"].add(item.number)
        if item.status >= 500:
            found["failed"].add(item.number)
            if any((item.page, j) in visible for j in item.error):
                found["paired"].add(item.number)
    return found


def _view(bodies, n, cap):
    lines = [s.splitlines() for s in bodies]
    first = {(p, i) for p, group in enumerate(lines) for i in range(max(0, len(group) - n), len(group))}
    full = {(p, i) for p, group in enumerate(lines) for i in range(len(group))}
    choices = {
        p: log_second_page.plan(bodies[p], n, "diverse", byte_cap=cap)
        for p, group in enumerate(lines)
        if len(group) > n
    }
    pool = {(p, i) for p, page in choices.items() for i in page.indexes}
    screens = {}
    for mode in log_excerpt.MODES:
        screen = log_excerpt.select(bodies, n, byte_cap=cap, mode=mode)
        indexes = excerpt._verify(bodies, lines, choices, screen, n, cap)
        screens[mode] = first.union(indexes)
    return {"first": first, "full": full, "pool": first | pool, **screens}


def measure(bodies, requests, n, cap=4096):
    views = _view(bodies, n, cap)
    observed = {key: witnesses(requests, visible) for key, visible in views.items()}
    results = {}
    for kind in KINDS:
        have = observed["first"][kind]
        hidden = observed["full"][kind] - have
        in_pool = observed["pool"][kind] - have
        source._require(in_pool <= hidden)
        counts = {
            "first": len(have),
            "hidden": len(hidden),
            "missing_runs": int(bool(hidden)),
            "in_pool": len(in_pool),
        }
        for mode in log_excerpt.MODES:
            new = observed[mode][kind] - have
            source._require(new <= in_pool)
            counts[mode] = len(new)
            counts[mode + "_hits"] = int(bool(new))
        results[kind] = counts
    return results


def _totals(records):
    counts = Counter()
    tests = {}
    for raw in records:
        rows, bodies, requests = retained_requests.inspect(raw, counts)
        counts["runs"] += 1
        counts["frontend_pages"] += sum(row["service"] == "frontend" for row in rows)
        counts["pages_with_requests"] += len({item.page for item in requests})
        counts["request_positions"] += len(requests)
        counts["with_requests"] += int(bool(requests))
        for n in source._LIMITS:
            group = tests.setdefault(str(n), {})
            for kind, stats in measure(bodies, requests, n).items():
                group.setdefault(kind, Counter()).update(stats)
    return {"version": 1, "byte_cap": 4096, "original": counts, "cohort": tests}


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    source._require(tuple(p.name for p in files) == trajectory_cost.FILES)
    return _totals(holmes_io.read_response(p) for p in files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh path")
    try:
        data = audit()
        encoded = json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as file:
            file.write(encoded)
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Could not verify retained request replay.\n")
    print(json.dumps([data["original"], data["cohort"]["10"]]))


if __name__ == "__main__":
    main()
