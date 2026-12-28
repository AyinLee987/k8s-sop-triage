"""Exhaustive, offline evidence withdrawal at the first complete scope warning.

python -B -I -S tests/monitor_witness_pages.py
Issue numbers are local to one history. No request-level data leave the audit.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_population_replay as replay

from scripts import trajectory_cost
from triage import (
    cart_request_review,
    monitor_log_scope,
    monitor_population,
    population,
    population_ranks,
    request_sample,
    symptom_scope,
    tool_coach,
)

_require = replay._require


def _candidates(arrivals):
    """Keep both counted and veto-only pages, even if no row survives in the full view."""
    result = {}
    for pos, req, reply in arrivals:
        veto = []
        try:
            page = cart_request_review._page(
                req, reply, fill_log_default=True, veto_pages=veto
            )
        except cart_request_review._INVALID:
            page = None
        if page or veto:
            result[pos["issued"]] = (pos, req, reply)
    return result


def _facts(arrivals):
    facts = {}
    for _, _, row in monitor_log_scope._distinct(arrivals):
        item = request_sample.completion(row)
        group = request_sample.category(item)
        if group:
            key = row["http.req.id"]
            _require(key not in facts)
            # Full-row serialization distinguishes true, 1 and 1.0.
            facts[key] = (
                group,
                item.ms,
                json.dumps(row, sort_keys=True, allow_nan=False),
            )
    return facts


def _explain(bounds, pages, latest, target):
    """No monotonicity assumption. Missing entries failed the original-fact check."""
    choices = [s for s, value in bounds.items() if value >= target]
    _require(pages in choices and frozenset() not in choices)
    minimal = sorted(
        (sorted(s) for s in choices if not any(t < s for t in choices)),
        key=lambda s: (len(s), s),
    )
    return {
        "latest": bounds.get(latest, 0) >= target,
        "sufficient": len(choices),
        "smallest": [s for s in minimal if len(s) == len(minimal[0])],
        "minimal": minimal,
        "intersection": sorted(frozenset.intersection(*choices)),
        "single_loss": sorted(i for i in pages if bounds.get(pages - {i}, 0) < target),
    }


def withdraw(prefix, note):
    turn = note["through_turn"]
    arrivals = tool_coach._arrivals(prefix, latest_only=False)
    candidates = _candidates(arrivals)
    pages = frozenset(candidates)
    latest = frozenset(
        i for i, (pos, _, _) in candidates.items() if pos["turn"] == turn
    )
    refs = [s["issued"] for s in note["sources"]]
    _require(set(refs) <= pages and latest)
    result = {
        "turn": turn,
        "references": refs,
        "pages": sorted(pages),
        "latest": sorted(latest),
        "visible": note["visible"],
        "minimum": note["unaccounted_min"],
    }
    if len(pages) > 10:
        return dict(result, state="over_limit")
    stats = monitor_log_scope._summary(prefix)
    record = {"messages": prefix}
    _, checkout = symptom_scope.monitor_bounds(record)
    ranks = population_ranks.read(record)
    original = _facts(arrivals)
    _require(len(original) == note["visible"])
    bounds, rejected = {}, []
    for size in range(len(pages) + 1):
        for ids in combinations(candidates, size):
            facts = _facts([candidates[i] for i in ids])
            tally = Counter((group, ms) for group, ms, _ in facts.values())
            view = population._summary(tally, stats, checkout, ranks)
            value = view["unmatched_min"]
            if size == len(pages):
                _require(
                    facts == original
                    and value == note["unaccounted_min"]
                    and view["count"] == note["visible"]
                    and view["count_min"] == note["count_min"]
                    and (view["ranks"]["unmatched_min"] if view["ranks"] else None)
                    == note["rank_min"]
                )
            revived = sum(original.get(k) != v for k, v in facts.items())
            if revived:
                rejected.append({"pages": list(ids), "new": revived, "minimum": value})
            else:
                bounds[frozenset(ids)] = value
    _require(
        len(bounds) + len(rejected) == 2 ** len(pages) and bounds[frozenset()] == 0
    )
    return dict(
        result,
        state="checked",
        rejected=rejected,
        latest_bound=bounds.get(latest),
        any_positive=_explain(bounds, pages, latest, 1),
        preserved=_explain(bounds, pages, latest, note["unaccounted_min"]),
    )


def first(messages):
    prefix, pending, turn = [], set(), 0
    for msg in messages:
        role = msg["role"]
        if role == "assistant":
            calls = msg["tool_calls"]
            _require(not pending and calls)
            pending = {req["id"] for req in calls}
            _require(len(pending) == len(calls))
            prefix.append({"role": role, "tool_calls": calls})
            turn += 1
        elif role == "tool":
            pending.remove(msg["tool_call_id"])
            prefix.append(msg)
            if pending:
                continue
            note = monitor_population.inspect(prefix)
            _require(note["state"] != "invalid" and note["through_turn"] == turn)
            if note["state"] == "check_scope":
                return withdraw(prefix, note)
        else:
            _require(not turn and role in ("user", "system"))
            if role == "user":
                prefix.append({"role": role, "content": msg["content"]})
    _require(turn and not pending)
    return {"state": "no_trigger"}


def audit():
    return {
        Path(name).stem: first(messages)
        for name, messages in zip(
            trajectory_cost.FILES, replay._histories(), strict=True
        )
    }


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=True, allow_nan=False))
