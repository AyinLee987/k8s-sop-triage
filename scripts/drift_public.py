"""Which tool decisions actually contain a public statement while the source is checkable?

Only coordinates and presence indicators leave this process. No judgement is
inferred from a tool choice or from a missing statement.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import catalog_coach, decision_terminal, dispatch_review, holmes_io
from triage.redecision import require


def positions(history):
    require(history and history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
    holmes_io.completed_tools(history)
    turns, _ = dispatch_review._inventory(history)
    public, source, route = [], [], []
    turn = 0
    for i, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        turn += 1
        require(bool(msg.get("tool_calls")) == (turn < turns))
        if turn < turns:
            content = msg.get("content")
            require(content is None or type(content) is str)
            if content and content.strip():
                public.append(turn)
        evidence = catalog_coach.context(history[:i])
        if evidence:
            require(evidence["decision"] == turn and evidence["visible_from"] <= turn)
            source.append(turn)
            if info := evidence.get("route"):
                require(info["visible_from"] <= turn)
                route.append(turn)
    require(turn == turns)
    final = {
        key: value for key, value in history[-1].items() if key not in ("token_count", "reasoning_content")
    }
    require(type(final.get("content")) is str)
    check = decision_terminal.review(history[:-1], final, turn)
    premise = None
    if check and check["kind"] in ("check_recommendation_caller", "check_recommendation_product_route"):
        premise = check["kind"]
        require(turn in (source if premise.endswith("_caller") else route))
    return {
        "submitted": turn,
        "public_tools": public,
        "source": source,
        "route": route,
        "public_with_source": [t for t in public if t in source],
        "public_with_route": [t for t in public if t in route],
        "terminal_check": premise,
    }


def collect():
    records = {}
    for name, history, _ in redecision.histories():
        require(name not in records)
        records[name] = positions(history)
    rows = list(records.values())
    counts = {
        "runs": len(rows),
        "tools": sum(r["submitted"] - 1 for r in rows),
        "with_text": sum(len(r["public_tools"]) for r in rows),
        "source_runs": sum(bool(r["source"]) for r in rows),
        "source_tools": sum(t < r["submitted"] for r in rows for t in r["source"]),
        "source_tools_with_text": sum(len(r["public_with_source"]) for r in rows),
        "route_tools": sum(t < r["submitted"] for r in rows for t in r["route"]),
        "route_tools_with_text": sum(len(r["public_with_route"]) for r in rows),
        "terminal_checks": sum(bool(r["terminal_check"]) for r in rows),
    }
    return {"counts": counts, "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never reveal private transcript text
        sys.exit("Unable to verify decision coverage.")
