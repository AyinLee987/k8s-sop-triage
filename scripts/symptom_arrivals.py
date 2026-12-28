"""Compare two observable symptom classes in the checked FL learning histories.

Run python -B -m scripts.symptom_arrivals. Only counts/positions leave the
process. Batch n becomes readable before decision n+1. No time alignment,
inference of root cause, or attribution of the author's intent.
"""

from __future__ import annotations

import csv
import sys
from itertools import pairwise
from typing import NamedTuple

from scripts.log_source_claims import ordered
from triage import dispatch_review, monitor_log_scope, request_sample, tool_coach


class Counts(NamedTuple):
    slow_other_status: int
    errors: int

    @property
    def both(self):
        return bool(self.slow_other_status and self.errors)


def count(arrivals):
    slow = errors = 0
    for _, _, row in monitor_log_scope._distinct(arrivals):
        item = request_sample.completion(row)
        if not request_sample.category(item):
            continue
        if item.status >= 500:
            errors += 1
        elif item.ms >= 180:
            slow += 1
    return Counts(slow, errors)


def prefixes(history):
    """Drop public prose for tool validation. Never evaluate partial batches."""
    if history[-1]["role"] != "assistant" or history[-1].get("tool_calls"):
        raise ValueError("missing final answer")
    current = []
    for msg in history[:-1]:
        role = msg["role"]
        if role == "assistant":
            if not msg.get("tool_calls"):
                raise ValueError("empty batch")
            if current and current[-1]["role"] == "tool":
                yield current.copy()
            current.append({"role": role, "tool_calls": msg["tool_calls"]})
        elif role == "user":
            current.append({"role": role, "content": msg["content"]})
        elif role == "tool":
            current.append(msg)
        elif role != "system" or current:
            raise ValueError("unexpected role")
    yield current


def series(history):
    for i, prefix in enumerate(prefixes(history), 1):
        batches, _ = dispatch_review._inventory(prefix, complete=True)
        if batches != i:
            raise ValueError("unexpected query sequence")
        replies = tool_coach._arrivals(prefix, latest_only=False)
        yield count(replies), count([r for r in replies if r[0]["turn"] == i])


def summary(case, blind, stats, timeline):
    full, last = zip(*timeline, strict=True)
    slow, errors = stats["slow"], stats["http_5xx"]

    def first(values):
        return next((i for i, ok in enumerate(values, 1) if ok), 0)

    return {
        "case": case,
        "paper": blind,
        "slow": slow,
        "errors": errors,
        "primary": int(slow > errors > 0),
        "batches": len(full),
        "first_slow_non5": first(c.slow_other_status for c in full),
        "first_5xx": first(c.errors for c in full),
        "first_both": first(c.both for c in full),
        "lost_slow_non5": sum(
            bool(a.slow_other_status) and not b.slow_other_status
            for a, b in pairwise(full)
        ),
        "lost_5xx": sum(bool(a.errors) and not b.errors for a, b in pairwise(full)),
        "end_slow_non5": full[-1].slow_other_status,
        "end_5xx": full[-1].errors,
        "first_batch_alone": first(c.both for c in last),
        "last_slow_non5": last[-1].slow_other_status,
        "last_5xx": last[-1].errors,
    }


def audit(case, blind, history):
    prefix = next(prefixes(history))
    stats = monitor_log_scope._summary(prefix)
    if stats is None:
        raise ValueError("no valid initial summary")
    return summary(case, blind, stats, list(series(history)))


def main():
    rows = sorted(
        (audit(case, i, h) for i, (case, h, _) in enumerate(ordered(), 1)),
        key=lambda row: row["case"],
    )
    if sum(r["batches"] for r in rows) != 451:
        raise ValueError("new cohort")
    writer = csv.DictWriter(sys.stdout, fieldnames=tuple(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
