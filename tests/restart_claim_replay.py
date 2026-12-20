"""Audit source and destination coordinates on the fixed learning archive. No grading."""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import restart_report_replay as reports

from scripts import redecision
from triage import holmes_io, incident_overview, restart_claim, trajectory
from triage.redecision import require


def _field(obj, path):
    for token in path.split("."):
        obj = obj[int(token)] if type(obj) is list else obj[token]
    return obj


def _audit(raw, history, report, note):
    row = note["table"]
    position = row["issued"] - 1
    sent = [req for m in history if m["role"] == "assistant" for req in m.get("tool_calls") or []]
    received = [m for m in history if m["role"] == "tool"]
    req = sent[position]
    require(req["id"] == received[row["returned"] - 1]["tool_call_id"])
    columns = json.loads(req["function"]["arguments"])["columns"].split(",")
    require(columns[row["column"] - 1].partition(":")[2] == reports.scope._FIRST)
    tables = reports.scope.tables(history, raw["tool_calls"], Counter())
    (match,) = [t for t in tables if t["issued"] == row["issued"]]
    require(all(match[k] == row[k] for k in ("scope", "turn", "visible_from")))
    require(match["scope"] == "first" and set(match["rows"].values()) == {(0,)})
    require(row["rows"] == row["counters"] == len(match["rows"]) and row["nonzero"] == 0)
    require(note["turn"] == sum(m["role"] == "assistant" for m in history) >= row["visible_from"])
    require(reports._WIDE.search(_field(report, note["field"])))


def audit():
    stats, sections, selected = Counter(), Counter(), Counter()
    lag = []
    for _, raw in redecision._records():
        stats["records"] += 1
        messages = holmes_io.evidence_history(raw)
        pending = {k: v for k, v in messages[-1].items() if k != "token_count"}
        note = restart_claim.review(messages[:-1], pending)
        trace = trajectory.review(raw)
        section_text = "\n".join(incident_overview._restart(raw, trace))
        require(bool(note) == bool(section_text))
        if trace["state"] not in ("review", "no_flags"):
            require(not note)
            continue
        stats["readable"] += 1
        report = trajectory.parse_report(raw)
        require(report)
        if not reports.broad(report):
            require(not note)
            continue
        stats["broad"] += 1
        for section in ("root_causes", "not_causes"):
            sections[section] += reports.broad(report.get(section, []))
        if note:
            _audit(raw, messages, report, note)
            row = note["table"]
            cid = [m["tool_call_id"] for m in messages if m["role"] == "tool"][row["returned"] - 1]
            (call,) = [i for i, c in enumerate(raw["tool_calls"], 1) if c["tool_call_id"] == cid]
            require(note["field"] in section_text and f"归档调用 #{call}。" in section_text)
            stats["overview"] += 1
            stats["out_of_order"] += row["issued"] != row["returned"]
            stats["verified"] += 1
            selected[note["field"].split(".")[0]] += 1
            lag.append(note["turn"] - note["table"]["visible_from"])
    require(stats["records"] == 24)
    return {
        "reports": stats,
        "broad_in": sections,
        "verified_in": selected,
        "turns_after_first_visibility": ([min(lag), statistics.median(lag), max(lag)] if lag else []),
    }


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
