"""Offline coverage and history-token load for invited first-issue reviews.

Budget is NET of the separate question, tools, templating and generation.
Never construct a truncated model input or pass one to an evidence reader.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import decision_drift, drift_prompt, holmes_io
from triage.redecision import require

_LIMITS = (8192, 16384, 32768, 65536)
_WINDOWS = (1, 2, 4, 8, 16)


@dataclass(frozen=True)
class Investigation:
    start: int
    batches: tuple[int, ...]
    first: int | None


def measure(history):
    """Bind first findings to original turns before consulting the terminal control."""
    require(
        type(history) is list
        and history
        and history[-1]["role"] == "assistant"
        and not history[-1].get("tool_calls")
    )
    rows = history[:-1]
    if not all(holmes_io.valid_counter(m.get("token_count")) and m["token_count"] > 0 for m in rows):
        return None
    turn, _ = drift_prompt._checked_history(rows)
    starts = [i for i, m in enumerate(rows) if m["role"] == "assistant"]
    require(len(starts) == turn and turn > 0)
    sizes = []
    found = []
    for t, i in enumerate(starts, 1):
        end = i + 1 + len(rows[i]["tool_calls"])
        require(end == (starts[t] if t < turn else len(rows)))
        sizes.append(sum(m["token_count"] for m in rows[i:end]))
        if not found:
            found = decision_drift._completed_actions(rows[:end], t)
    full = decision_drift.locate(history, compacted=False)
    require(full and full["last"] == "answer" and full["turns"] == turn + 1)
    tools = [item for item in decision_drift.verified_actions(full) if item["issued"] is not None]
    first = [item for item in tools if item["turn"] == tools[0]["turn"]]

    def coords(items):
        return [(v["turn"], v["issued"], v["kind"], v["verified_by"]) for v in items]

    require(coords(first) == coords(found))
    return Investigation(
        sum(m["token_count"] for m in rows[: starts[0]]), tuple(sizes), found[0]["turn"] if found else None
    )


def retained(case, *, limit=None, window=None):
    """Return count of intact trailing batches and their history cost including the original task."""
    require((limit is None) != (window is None))
    value = limit if limit is not None else window
    require(type(value) is int and value > 0)
    used = case.start
    count = 0
    for size in reversed(case.batches):
        if count == window or (limit is not None and size > limit - used):
            break
        used += size
        count += 1
    return count, used if count else 0


def tail(cases, **policy):
    out = Counter(
        histories=0,
        tokens=0,
        affected_tokens=0,
        no_batch=0,
        lost_first=0,
        kept_first_only_partial_history=0,
        kept_everything=0,
    )
    for case in cases:
        n, cost = retained(case, **policy)
        out["histories"] += int(n > 0)
        out["tokens"] += cost
        if case.first is None:
            continue
        out["affected_tokens"] += cost
        if not n:
            out["no_batch"] += 1
        elif len(case.batches) - n >= case.first:
            out["lost_first"] += 1
        elif n < len(case.batches):
            out["kept_first_only_partial_history"] += 1
        else:
            out["kept_everything"] += 1
    return dict(out)


def schedule(cases, when, limit=None):
    """Simulated complete-prefix reviews. Only 'handoff' uses hindsight about the end."""
    require(when in ("handoff", "immediate") or (type(when) is int and when in (4, 8)))
    require(limit is None or (type(limit) is int and limit > 0))
    total = Counter(
        reviews=0,
        tokens=0,
        affected_tokens=0,
        no_finding_reviews=0,
        no_finding_tokens=0,
        covered=0,
        over_budget=0,
    )
    for case in cases:
        cost = case.start
        covered = False
        for turn, size in enumerate(case.batches, 1):
            cost += size
            if when == "handoff":
                due = turn == len(case.batches)
            elif when == "immediate":
                due = turn == case.first
            else:
                due = turn % when == 0
            if not due:
                continue
            if limit is not None and cost > limit:
                total["over_budget"] += 1
                continue
            total["reviews"] += 1
            total["tokens"] += cost
            if case.first is None:
                total["no_finding_reviews"] += 1
                total["no_finding_tokens"] += cost
            else:
                total["affected_tokens"] += cost
                covered |= turn >= case.first
        total["covered"] += int(covered)
    return dict(total)


def run():
    observations = [measure(h) for _, h, _ in redecision.histories()]
    require(len(observations) == 24)
    cases = [x for x in observations if x is not None]
    affected = [x for x in cases if x.first is not None]
    if len(cases) == 24:
        require(sum(len(x.batches) for x in cases) == 451 and len(affected) == 18)
    return {
        "counted": len(cases),
        "unknown_counts": len(observations) - len(cases),
        "affected": len(affected),
        "tail_batches": {str(k): tail(cases, window=k) for k in _WINDOWS},
        "budgets": {
            str(cap or "uncapped"): {
                **({"tail": tail(cases, limit=cap)} if cap else {}),
                **{str(when): schedule(cases, when, cap) for when in ("handoff", "immediate", 4, 8)},
            }
            for cap in (*_LIMITS, None)
        },
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - private records must not reach the console
        raise SystemExit("Could not verify review history accounting.") from None
