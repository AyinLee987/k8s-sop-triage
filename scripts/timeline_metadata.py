"""Project the first metadata findings and subsequent jq evidence into a local timeline."""

from __future__ import annotations

from scripts import drift_followup
from triage import (
    decision_drift,
    drift_metadata_followup,
    drift_prompt,
    holmes_io,
    metadata_receipt,
    tool_coach,
)
from triage.redecision import require


def _sources(rows, first):
    wanted = {f["issued"] for f in first if f["kind"] == "metadata_path"}
    sources = {}
    for pos, req, reply in tool_coach._arrivals(rows):
        if pos["issued"] not in wanted:
            continue
        args = drift_metadata_followup._origin(pos, req, reply)
        if not args:
            continue
        _, field, key = metadata_receipt._TARGETS[args["kind"]]
        path = f".metadata.{field}.{key}"
        columns = [i for i, s in enumerate(args["columns"].split(","), 1) if s.partition(":")[2] == path]
        require(columns)
        sources[pos["issued"]] = {
            **pos,
            "columns": columns,
            "resource": args["kind"],
            "original_filter": bool(args.get("filter_pattern")),
            "peers": [],
        }
    return sources


def _freeze(history):
    first = []
    sources = {}
    turns = 0
    for i, m in enumerate(history):
        if m["role"] != "assistant":
            continue
        turns += 1
        if turns == 1 or (first and not sources):
            continue
        rows = history[:i]
        if not first:
            turn, _ = drift_prompt._checked_history(rows)
            require(turn == turns - 1)
            first = decision_drift._completed_actions(rows, turn)
            if first:
                sources = _sources(rows, first)
                require(all(s["visible_from"] == turns for s in sources.values()))
            continue
        batch = drift_metadata_followup.latest(rows, first)
        require(batch["through_turn"] == turns - 1)
        for page in batch["pages"]:
            source = sources[page["prior_issued"]]
            require(page["visible_from"] == turns and source["turn"] == page["prior_turn"])
            require(page["resource"] == source["resource"] and source["visible_from"] <= page["turn"])
            # Only fixed categories, booleans and counts. No query, values or object names.
            fields = (
                "turn",
                "issued",
                "visible_from",
                "first_attempt",
                "first_value",
                "projection",
                "selected",
                "changed_selectors",
                "state",
                "values",
            )
            source["peers"].append({k: page[k] for k in fields if k in page})
    return turns, list(sources.values())


def project(raw, row):
    """Bind sealed observations to archive positions after the final visible decision."""
    history = holmes_io.evidence_history(raw)
    view = row["replay"]
    require(history and view["available"] is True and holmes_io._same_json(raw.get("num_compactions", 0), 0))
    turns, groups = _freeze(history)
    require(holmes_io._same_json(turns, row["turns"]))
    drift_followup.bind(history, raw["tool_calls"], {"rows": groups})
    events = view["events"]
    require(len(events) == len(raw["tool_calls"]))
    for group in groups:
        for item in (group, *group["peers"]):
            call = item.pop("archive")
            require(type(call) is int and 1 <= call <= len(events))
            event = events[call - 1]
            tool = "kubernetes_tabular_query" if item is group else "kubernetes_jq_query"
            require(event["tool"] == tool and event["response"] == "verified")
            item["call"] = call
            require(all(holmes_io._same_json(event[k], item[k]) for k in ("call", "turn", "visible_from")))
    return groups
