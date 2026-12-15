"""Construct two synthetic final polls from each visible FL monitor summary.

Only the displayed line constrains the populations. Global ranks and the
checkout median are held fixed, but the unreported distribution can vary.
All non-checkouts use GET / in this synthetic model. The route breakdown
describes these witnesses and cannot reconstruct historical route counts.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.monitor_counterfactual import MAX_REQUESTS, SIDES, _events, _line
from scripts.trajectory_cost import DEFAULT, sources
from triage import (
    current_witness,
    holmes_io,
    population_ranks,
    remediate,
    route_prompt,
    route_snapshot,
    symptom_scope,
)
from triage.kube import KubeResult

_START = datetime.fromisoformat("2000-01-01T00:00:00+00:00")
_CHECKOUT = "POST /cart/checkout"


class _Unavailable(ValueError):
    """A fixed reason code without any source text."""


def _read_count(section, snapshot):
    """Check the actual visible checkout column, including the empty-route shorthand."""
    prefix = _CHECKOUT + " | "
    lines = [line[len(prefix) :] for line in section.splitlines() if line.startswith(prefix)]
    row = snapshot["routes"][_CHECKOUT]
    if len(lines) != 1:
        raise _Unavailable("missing_checkout_row")
    if not row["n"] and lines[0] == "0 笔":
        return 0
    fields = lines[0].split()
    if len(fields) != len(route_snapshot.FIELDS):
        raise _Unavailable("invalid_checkout_row")
    text = fields[route_snapshot.FIELDS.index("ge180")]
    if text != str(row["ge180"]):
        raise _Unavailable("wrong_checkout_column")
    return int(text)


def _poll(stats, ranks, witness, original):
    buckets, events = _events(stats, ranks, witness)
    # The displayed seconds set the synthetic read duration. No archived
    # timestamp, request ID or session is needed for any event.
    seconds = stats["seconds"]
    end = _START + timedelta(seconds=seconds)
    stamp = end.strftime("%Y-%m-%dT%H:%M:%SZ")
    for event in events:
        event["http.req.method"] = "POST" if event["http.req.path"] == remediate.CHECKOUT else "GET"
        event["timestamp"] = stamp
        event["session"] = "visitor-" + event["http.req.id"]
        event["severity"] = "error" if event["message"] == "request error" else "debug"
    body = "\n".join(map(json.dumps, events))
    clock = SimpleNamespace(time=end.timestamp, strptime=time.strptime)
    with patch.object(remediate, "time", clock):
        measured, _, snapshot = route_prompt.observe(
            SimpleNamespace(_run=lambda *_: KubeResult(True, body)),
            _START.strftime("%Y-%m-%dT%H:%M:%SZ"),
            min_seconds=0,
            max_seconds=0,
            span_from_since=True,
        )
    if snapshot is None or not route_snapshot.validate(measured, snapshot):
        raise _Unavailable("no_verified_snapshot")
    # Re-render the new measurements with the original public template.
    # This includes the displayed percentage and the exact checkout median.
    old = {k: v for k, v in measured.items() if k not in ("summary_revision", "seconds_basis")}
    if remediate.describe(old, checkout=True) != original:
        raise _Unavailable("displayed_values_differ")
    table = route_prompt.section(measured, snapshot)
    count = _read_count(table, snapshot)
    if count != witness["slow_orders"]:
        raise _Unavailable("witness_count_mismatch")
    routes = {name: row for name, row in snapshot["routes"].items() if row["n"]}
    return (
        (measured, snapshot),
        table,
        {"slow_orders": count, "buckets": buckets, "routes": routes},
    )


def _compare(original):
    record = {"messages": [{"role": "user", "content": symptom_scope.MARKER + original}]}
    stats = symptom_scope.monitor(record)
    ranks = population_ranks.read(record)
    if not stats or not ranks or ranks.get("current_template") or not ranks["legacy_possible"]:
        raise _Unavailable("unsupported_initial_measurement")
    if stats["requests"] > MAX_REQUESTS:
        raise _Unavailable("population_limit")
    if stats["orders"] and ranks["checkout_p50_ms"] is None:
        raise _Unavailable("undisplayed_checkout_median")
    solutions = current_witness.solve(stats, ranks)
    if not solutions:
        raise _Unavailable("no_integer_ms_witness")
    (first, left, low), (second, right, high) = (
        _poll(stats, ranks, solutions[side], original) for side in SIDES
    )
    if remediate.describe(first[0], checkout=True) != remediate.describe(second[0], checkout=True):
        raise _Unavailable("unequal_current_summaries")
    lo, hi = low["slow_orders"], high["slow_orders"]
    if lo > hi:
        raise _Unavailable("unordered_witnesses")
    flip = lo < stats["slow"] == hi
    row = {
        **{
            k: stats[k]
            for k in (
                "requests",
                "orders",
                "slow",
                "failed",
                "http_5xx",
                "card_refusals",
            )
        },
        **{k: ranks[k] for k in ("p50_ms", "p90_ms", "p99_ms", "checkout_p50_ms")},
        "minimum": low,
        "maximum": high,
        "same_summary": True,
        "different_tables": left != right,
        "distinguished": lo < hi and left != right,
        "only_checkout_flip": flip,
        "none_to_all": flip and lo == 0,
    }
    return row, (first, second)


def _trials():
    for path in sources(DEFAULT):
        try:
            original = _line(holmes_io.read_response(path))
        except (OSError, ValueError, RecursionError):
            yield path.stem, {"abstain": "missing_unique_initial_measurement"}, None
            continue
        try:
            row, pair = _compare(original)
        except _Unavailable as exc:
            row, pair = {"abstain": str(exc)}, None
        yield path.stem, row, pair


def pairs():
    """Yield (FL label, (stats, snapshot) at minimum, (stats, snapshot) at maximum)."""
    for label, _, pair in _trials():
        if pair is not None:
            first, second = pair
            yield label, first, second


def reproduce():
    rows = {label: row for label, row, _ in _trials()}
    reasons = Counter(row["abstain"] for row in rows.values() if "abstain" in row)
    flags = (
        "same_summary",
        "different_tables",
        "distinguished",
        "only_checkout_flip",
        "none_to_all",
    )
    summary = {
        "runs": len(rows),
        "pairs": len(rows) - sum(reasons.values()),
        "abstentions": dict(reasons),
        **{flag: sum(row.get(flag, False) for row in rows.values()) for flag in flags},
    }
    return {"version": 1, "summary": summary, "records": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output file")
    report = reproduce()
    payload = json.dumps(report, indent=2, allow_nan=False)
    with args.out.open("x", encoding="utf-8", newline="\n") as output:
        output.write(payload + "\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
