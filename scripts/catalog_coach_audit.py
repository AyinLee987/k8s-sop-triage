"""Measure prefix-only recommendation context; all historical calls stay inert."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_log_windows_audit as audit
from triage import cart_decision_review, catalog_coach

_require = audit._require


def _measure(messages):
    turns, _ = audit.dispatch_review._inventory(messages, complete=True)
    arrivals = audit.tool_coach._arrivals(messages, latest_only=False)
    data = Counter(decisions=turns + 1)
    refs = set()
    first = {}
    for turn, _, end in audit._completed(messages, arrivals):
        decision = turn + 1
        note = catalog_coach.context(messages[:end])
        data["batches"] += 1
        if not note:
            continue
        _require(note["decision"] == decision)
        for key in ("source", "route"):
            if key == "route" and "route" not in note:
                continue
            record = note if key == "source" else note["route"]
            if key not in first:
                _require(record["visible_from"] == decision)
                first[key] = decision
            data[key + "_active"] += 1
            data[key + "_terminal"] += int(decision == turns + 1)
            for which in ("image", "lists") if key == "source" else ("frontend", "lists"):
                ref = record[which]
                _require(ref["visible_from"] <= decision and ref["issued"] >= 1)
                refs.add(ref["issued"])
    _require(data["batches"] == turns)
    for key, decision in first.items():
        data[key + "_runs"] = 1
        data[key + "_lead"] = turns + 1 - decision
    return data, refs


def _freeze(record):
    _require(not audit.grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    history = audit.holmes_io.evidence_history(record)
    _require(history and audit.holmes_io.terminal_problem(record, record.get("result")) is None)
    prefix = history[:-1]
    stats, refs = _measure(prefix)
    records = {r["tool_call_id"]: r for r in record["tool_calls"]}
    _require(len(records) == len(record["tool_calls"]))
    for pos, req, reply in audit.tool_coach._arrivals(prefix, latest_only=False):
        if pos["issued"] in refs:
            _require(cart_decision_review._confirmed(records[req["id"]], req, reply))
            stats["receipts"] += 1
    _require(stats["receipts"] == len(refs))
    usage, _ = audit.trajectory_cost.audit(record)
    return {"counts": stats, "total_tokens": usage["total_tokens"]}


def collect():
    screens, labels, checks = audit.dispatch_coverage._checked(_freeze)
    counts = Counter()
    for row in screens.values():
        counts.update(row["counts"])
    groups = {}
    for kind in ("source", "route"):
        names = [n for n, v in screens.items() if v["counts"][kind + "_runs"]]
        groups[kind] = {
            "runs": len(names),
            "failed": sum(not labels[n]["passed"] for n in names),
            "lead_in_turns": sorted(screens[n]["counts"][kind + "_lead"] for n in names),
        }
    return {"version": 1, "sent": 0, **checks, "counts": counts, "groups": groups}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never echo private fields in diagnostics
        raise SystemExit("Could not verify the recommendation context.") from None
