"""Check regular preview coverage at each original draft. No modified prefix is continued."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import decision_drift, drift_repair
from triage.redecision import require


def _regular(row):
    return row["check"] in {"address", "quotes"}


def audit(history):
    counts = Counter(runs=1)
    # Generate every observation before looking at the full-history reference.
    rows = []
    turn = 0
    for i, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        turn += 1
        if not msg.get("tool_calls"):
            require(i == len(history) - 1)
            break
        result = drift_repair.inspect(history[: i + 1], compacted=False)
        require(result["state"] == "ready" and result["turn"] == turn)
        numbers = {r["issued"] for r in result["actions"]}
        require(len(numbers) == len(result["actions"]))
        counts["batches"] += 1
        counts["requests"] += len(msg["tool_calls"])
        counts["draft_batches"] += bool(numbers)
        counts["previews"] += len(result["previews"])
        counts["matched"] += len(numbers.intersection(result["previews"]))
        for r in result["actions"]:
            require(r["issued"] == counts["requests"] - len(msg["tool_calls"]) + r["position"])
            rows.append({**r, "turn": turn, "alone": len(numbers) == 1})

    full = decision_drift.locate(history, compacted=False)
    require(full and full["last"] == "answer")
    refs = decision_drift.verified_actions(full)
    expected = [r for r in refs if r["verified_by"] == "draft" and r["issued"] is not None]
    require(
        [(r["turn"], r["issued"], r["kind"]) for r in rows]
        == [(r["turn"], r["issued"], r["kind"]) for r in expected]
    )
    first = refs[0]["turn"] if refs else None
    first_rows = [r for r in rows if r["turn"] == first]
    counts["drafts"] = len(rows)
    counts["runs_with_drafts"] = bool(rows)
    counts["first_drafts"] = len(first_rows)
    counts["runs_first_draft"] = bool(first_rows)
    counts["runs_first_all_regular"] = (
        bool(first_rows)
        and all(r["verified_by"] == "draft" for r in refs if r["turn"] == first)
        and all(map(_regular, first_rows))
    )
    counts["runs_with_regular"] = any(map(_regular, rows))
    counts["runs_first_regular"] = any(map(_regular, first_rows))
    for r in rows:
        counts[r["kind"] + "/" + r["check"]] += 1
        counts["regular"] += _regular(r)
        counts["sole_draft_regular"] += _regular(r) and r["alone"]
        if r["turn"] == first:
            counts["first_" + r["kind"] + "/" + r["check"]] += 1
            counts["first_regular"] += _regular(r)
    return counts


def run():
    totals = Counter()
    for _, h, _ in redecision.histories():
        totals.update(audit(h))
    require(totals["runs"] == 24 and totals["batches"] == 451 and totals["requests"] == 898)
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never expose private input
        sys.exit("Unable to verify draft corrections.")
