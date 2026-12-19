"""Upper bound on explicit context for first same-resource metadata queries. Presence only."""

from __future__ import annotations

import json
from collections import Counter

from scripts import drift_metadata_first, drift_statement_windows, redecision
from triage.redecision import require


def opportunities(history, archive):
    origins = drift_metadata_first.audit(history, archive)
    if not origins:
        return []
    windows = drift_statement_windows.positions(history)
    public = set(windows["public_turns"])
    sizes = [len(m.get("tool_calls") or ()) for m in history if m["role"] == "assistant"]
    rows = []
    for source in origins:
        start = source["visible_from"]
        for peer in source["peers"]:
            turn = peer["turn"]
            require(source["turn"] < start <= turn < peer["visible_from"] <= len(sizes))
            rows.append(
                {
                    "prior_issued": source["issued"],
                    "issued": peer["issued"],
                    "turn": turn,
                    "batch_size": sizes[turn - 1],
                    "not_projected": peer.get("projection", {}).get("target") == "not_projected",
                    "same_turn": turn in public,
                    "prior_window": any(start <= t < turn for t in public),
                }
            )
    return rows


def count(rows):
    return {
        "queries": len(rows),
        "same_turn": sum(p["same_turn"] for p in rows),
        "same_turn_single": sum(p["same_turn"] and p["batch_size"] == 1 for p in rows),
        "prior_window": sum(p["prior_window"] for p in rows),
        "any_text": sum(p["same_turn"] or p["prior_window"] for p in rows),
        "concurrent": sum(p["batch_size"] > 1 for p in rows),
    }


def collect():
    total = Counter(runs=0)
    missing = Counter()
    for _, history, archive in redecision.histories():
        rows = opportunities(history, archive)
        total["runs"] += 1
        total.update(count(rows))
        missing.update(count([r for r in rows if r["not_projected"]]))
    return {"all": total, "not_projected": missing}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify public message boundaries.") from None
