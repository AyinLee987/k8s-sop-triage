"""Compare existing address preflight, exact receipt checks and previous drift locations."""

from __future__ import annotations

import json
from collections import Counter

from scripts import drift_positions, redecision
from triage import (
    decision_drift,
    endpoint_retry,
    endpoint_scope,
    query_outcome,
    query_preflight,
    tool_coach,
)
from triage.redecision import require


def _drafts(history, counts):
    rows = {}
    turn = n = 0
    for message in history:
        if message["role"] != "assistant":
            continue
        turn += 1
        for req in message.get("tool_calls") or ():
            n += 1
            action = endpoint_retry._request(req, n, turn)
            if not action:
                continue
            counts["slice_queries"] += 1
            if not action.shape:
                continue
            counts["parsed"] += 1
            if query_preflight.risk(req, n, turn) != "address_index":
                continue
            if endpoint_scope.pending_issue(action.params, action.shape, require_known=True):
                counts["unknown_scope"] += 1
                continue
            rows[n] = {
                "turn": turn,
                "issued": n,
                "access": action.shape.address_index,
                "nested_ports": bool(action.shape.port_key),
            }
    counts.update(turns=turn, calls=n, drafts=len(rows))
    return rows


def audit(history, archive):
    counts = Counter(runs=1)
    decision_drift._prefix(history, False)
    require(not history[-1].get("tool_calls"))
    drafts = _drafts(history, counts)
    if not drafts:
        return counts, []
    slots, _ = drift_positions.positions(history, archive)
    old = decision_drift.locate(history, compacted=False)
    require(old and old["calls"] == counts["calls"])
    actions = [e for e in decision_drift.actions(old) if decision_drift.locally_checkable(e)]
    first = actions[0]["turn"] if actions else None
    receipts = {p["issued"]: (p, r, m) for p, r, m in tool_coach._arrivals(history, latest_only=False)}
    times = []
    for n, row in drafts.items():
        pos, req, msg = receipts[n]
        require(pos["turn"] == row["turn"] < pos["visible_from"])
        slot = slots[n - 1]
        state = query_outcome.assess(
            req, msg, archive[slot - 1], issued=n, turn=row["turn"], reason="address_index"
        )
        row.update(archive=slot, visible_from=pos["visible_from"], state=state, baseline_turn=first)
        counts[state] += 1
        if state != "exact":
            continue
        same = any(e["issued"] == n for e in actions)
        row["already_counted"] = same
        counts["overlap" if same else "additional_calls"] += 1
        times.append((row["turn"], pos["visible_from"]))
    if times:
        counts["confirmed_runs"] += 1
        for index, label in enumerate(("draft", "visible")):
            t = min(pair[index] for pair in times)
            if first is None:
                when = "additional"
            elif t == first:
                when = "tied"
            else:
                when = "earlier" if t < first else "later"
            counts[f"{label}_{when}_runs"] += 1
    return counts, list(drafts.values())


def collect():
    records = {}
    counts = Counter()
    for label, h, a in redecision.histories():
        totals, rows = audit(h, a)
        counts.update(totals)
        if rows:
            records[label] = rows
    return {"records": records, "counts": dict(counts)}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - suppress private receipt details
        raise SystemExit("Could not verify the address comparison.") from None
