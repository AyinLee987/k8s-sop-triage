"""Exploratory screen of final reports in the fixed learning set, never a benchmark grader."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import restart_scope_replay as scope

from scripts import redecision
from triage import (
    holmes_io,
    query_review,
    tool_coach,
    tool_evidence,
    trajectory,
    turn_replay,
)
from triage.redecision import require

# Only formulations reviewed in these frozen reports. Do not join adjacent fields.
_WIDE = re.compile(
    r"(?:15\s*个\s*Pod\s*restartCount\s*全(?:为)?\s*0"
    r"|(?:(?:所有|全部)\s*Pod|Pod\s*全(?:部)?)\s*(?:(?:Running/)?Ready(?:、|\s*且))?\s*restartCount\s*=?\s*0)"
    r"(?![\w.])",
    re.IGNORECASE,
)


def fields(obj):
    if type(obj) is str:
        yield obj
    elif type(obj) is list:
        for x in obj:
            yield from fields(x)
    elif type(obj) is dict:
        for x in obj.values():
            yield from fields(x)


def broad(report):
    return any(_WIDE.search(s) for s in fields(report))


def _supplement(messages, calls, names, multi, table):
    """Inspect the exact, already reviewed projections in this manifest only."""
    kinds = set()
    supplemental = set()
    saved = {c["tool_call_id"]: c for c in calls}
    for pos, req, msg in tool_coach._arrivals(messages, latest_only=False):
        fn = req["function"]
        tool = fn["name"]
        require(
            tool
            in ("kubernetes_jq_query", scope._TOOL, "fetch_pod_logs", "boutique_pod_metrics", "fetch_skill")
        )
        if tool == "fetch_skill":
            continue  # Procedure text does not report a container state.
        if tool != "kubernetes_jq_query":
            if tool != scope._TOOL:
                require("restartcount" not in msg["content"].lower())
            continue
        params = query_review._object(fn["arguments"])
        if params["kind"].lower() not in ("pod", "pods"):
            require("restartcount" not in msg["content"].lower())
            continue
        state, body = turn_replay.visible_body(params, msg, tool)
        require(
            state == "verified"
            and not tool_evidence.problem(saved[req["id"]], params, msg, body.strip(), compare_archive=True)
        )
        data = query_review._object(body)
        category = query_review._classify("jq", params, data)
        if category == "denied":
            continue
        require(category == "nonempty" and params["namespace"] == "boutique")
        expr = params["jq_expr"].replace(" ", "")
        for row in data["results"]:
            name = row.get("name", row.get("pod"))
            if "restartCount" in expr:
                require(
                    "statuses:[.status.containerStatuses[]|{name,restarts:.restartCount,ready,state}]" in expr
                )
                require(
                    name in names
                    and row["statuses"]
                    and all(type(s["restarts"]) is int for s in row["statuses"])
                )
                supplemental.add(name)
            if name not in multi:
                continue
            for key, step, token in (
                ("containers", "spec", "containers:[.spec.containers[]|{name,"),
                ("images", "status", "images:[.status.containerStatuses[]?|{name:.name,"),
            ):
                if token in expr and len(row[key]) > 1:
                    require(pos["turn"] >= table["visible_from"])
                    containers = [v["name"] for v in row[key]]
                    require(set(containers) == {"log-shipper", "server"} and len(containers) == 2)
                    if step == "status":
                        require(containers[0] == "log-shipper")
                    kinds.add(step)
    require(len(kinds) <= 1)
    return next(iter(kinds), "log_only"), supplemental


def run():
    stats, corroboration = Counter(), Counter()
    for _, record in redecision._records():
        stats["records"] += 1
        review = trajectory.review(record)
        if review["state"] not in ("review", "no_flags"):
            stats["abstained"] += 1
            continue
        report = trajectory.parse_report(record)
        require(report)
        stats["readable"] += 1
        messages, calls = holmes_io.evidence_history(record), record["tool_calls"]
        tables = scope.tables(messages, calls, Counter())
        stats["first_only"] += bool(tables) and all(x["scope"] == "first" for x in tables)
        if not broad(report):
            continue
        stats["broad"] += 1
        (table,) = tables
        names = set(table["rows"])
        require(table["scope"] == "first" and len(names) == 15 and set(table["rows"].values()) == {(0,)})
        multi = set()
        for page in scope.archive._trace(messages, calls):
            if not page.get("multiple_containers") or page["service"] == "loadgenerator":
                continue
            params = calls[page["call"] - 1]["result"]["params"]
            if params["namespace"] == "boutique" and params["pod_name"] in names:
                multi.add(params["pod_name"])
        require(multi)
        step, extra = _supplement(messages, calls, names, multi, table)
        corroboration[step] += 1
        stats["other_counter_query"] += bool(extra)
        stats["other_counter_rows"] += len(extra)
        stats["other_counter_same_multi"] += bool(multi & extra)
    require(stats["records"] == 24 and stats["readable"] == 20)
    return {"reports": stats, "later_named_evidence": corroboration}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
