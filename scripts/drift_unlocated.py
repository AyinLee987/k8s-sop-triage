"""Which visible failures remain when the localization rules find no agent error?

Retrospective join only. A shared action coordinate is not proof of causation.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_error_scope, redecision
from triage import decision_drift, holmes_io
from triage.redecision import require


def audit(history, archive):
    report, scope = drift_error_scope._reconcile(history, archive)
    positions = decision_drift.verified_actions(report)
    verified = {(p["turn"], p["issued"]) for p in positions if p["issued"] is not None}
    statuses = Counter(call["result"]["status"] for call in archive)
    require(statuses.keys() <= {"success", "error", "no_data"})
    _, framing = holmes_io.diagnosis_block(history[-1]["content"])
    errors = scope["errors"]
    require(statuses["error"] == sum(e["layer"] == "client" for e in errors))
    counts = Counter(
        runs=1,
        calls=scope["calls"],
        batches=scope["decisions"] - 1,
        runs_with_errors=int(bool(errors)),
        verified_tools=len(verified),
        same_action=sum((e["turn"], e["issued"]) in verified for e in errors),
    )
    counts.update({"outer_" + k: v for k, v in statuses.items()})
    counts.update(e["layer"] + "_" + e["category"] for e in errors)
    counts["answer_" + framing] += 1
    category = "located" if positions else "unlocated"
    data = {
        "calls": scope["calls"],
        "terminal_turn": scope["decisions"],
        "answer_format": framing,
        "failures": [
            {k: e[k] for k in ("turn", "issued", "visible_from", "layer", "category")} for e in errors
        ],
    }
    return category, counts, data


def collect():
    groups = {k: Counter() for k in ("located", "unlocated")}
    records = {}
    for name, history, archive in redecision.histories():
        category, counts, data = audit(history, archive)
        groups[category].update(counts)
        if category == "unlocated":
            require(name not in records)
            records[name] = data
    totals = groups["located"] + groups["unlocated"]
    require((totals["runs"], totals["batches"], totals["calls"]) == (24, 451, 898))
    return {"groups": groups, "unlocated": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never emit private evidence
        sys.exit("Could not reconcile unlocated investigations.")
