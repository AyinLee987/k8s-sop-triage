"""Compare retry-count claims under masked and incomplete client telemetry."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from triage import quote_attempts

from . import cart_attempt

_ARMS = ("unary", "stats", "either", "unknown")
_FIELDS = ("observed_spans", "attempts", "failed_attempts", "final", "recovered", "next_check")


def _packet(spans, scope, complete):
    return {"scope": scope, "complete": complete, "spans": list(spans)}


def _predict(packets):
    # Never pass the source row, name, HTTP status, server facts, trial order or
    # attempt ledger into the decision function.
    frozen = {}
    for view in packets:
        key = (view["scope"], view["complete"], tuple(view["spans"]))
        if key not in frozen:
            note = quote_attempts.review(view)
            if not note or set(note) != set(_FIELDS):
                raise ValueError("missing attempt decision")
            frozen[key] = tuple(note[k] for k in _FIELDS)
        yield dict(zip(_FIELDS, frozen[key]))


def _score(rows, arm):
    scope = {"unary": "logical", "stats": "attempt"}.get(arm, arm)
    packets = [_packet(row["Spans"], scope, True) for row in rows]
    notes = list(_predict(packets))
    # Ground truth is first used after all decisions have been frozen.
    possible = defaultdict(set)
    for view, row in zip(packets, rows):
        possible[tuple(view["spans"])].add(len(row["Attempts"]))
    exact = wrong = naive = unique = recovered = 0
    for view, note, row in zip(packets, notes, rows):
        attempts = row["Attempts"]
        n = len(attempts)
        unique += len(possible[tuple(view["spans"])]) == 1
        naive += len(view["spans"]) != n
        if note["final"] not in (None, attempts[-1]):
            raise ValueError("unjustified terminal status")
        if note["attempts"] is not None:
            exact += 1
            wrong += (
                note["attempts"] != n
                or note["failed_attempts"] != sum(s != "OK" for s in attempts)
                or note["recovered"] != (n > 1 and attempts[-1] == "OK")
            )
            recovered += int(note["recovered"])
        elif note["failed_attempts"] is not None or note["recovered"] is not None:
            raise ValueError("unjustified retry detail")
    if wrong:
        raise ValueError("unexpected retry claim")
    return {
        "requests": len(rows),
        "distinct_observations": len(possible),
        "identifiable_in_panel": unique,
        "count_spans_wrong": naive,
        "exact": exact,
        "abstained": len(rows) - exact,
        "incorrect": wrong,
        "recovered_identified": recovered,
        "outcomes": [
            {"spans": list(key), "possible_attempts": sorted(counts)}
            for key, counts in sorted(possible.items())
        ],
    }


def _incomplete(rows):
    packets = []
    for row in rows:
        spans = row["Spans"]
        for mask in range((1 << len(spans)) - 1):
            subset = [s for i, s in enumerate(spans) if mask & (1 << i)]
            packets.append(_packet(subset, "attempt", False))
    notes = list(_predict(packets))
    if any(
        note["next_check"] != "coverage"
        or any(note[k] is not None for k in ("attempts", "failed_attempts", "recovered", "final"))
        for note in notes
    ):
        raise ValueError("unexpected decision on partial data")
    return {"deletion_patterns": len(notes), "abstained": len(notes)}


def measure(rows):
    cart_attempt.measure(rows)
    panels = {}
    for arm in _ARMS:
        sample = [row for row in rows if arm in ("either", "unknown") or row["Mode"] == arm]
        panels[arm] = _score(sample, arm)
    return {
        "summary": {arm: {k: v for k, v in r.items() if k != "outcomes"} for arm, r in panels.items()},
        "collisions": {arm: r["outcomes"] for arm, r in panels.items()},
        "incomplete": _incomplete([r for r in rows if r["Mode"] == "stats"]),
    }


def run(source, repeats):
    raw = cart_attempt.run(source, repeats)
    return {
        "version": 1,
        "revision": raw["revision"],
        "synthetic": True,
        "repeats": repeats,
        **measure(raw["rows"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify client retry evidence.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
