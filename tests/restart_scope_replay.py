"""Audit only verified table projections and their visibility before a multi-container log page."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from itertools import chain
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_handoff_replay as archive

from triage import (
    decision_columns,
    query_review,
    tool_coach,
    tool_evidence,
    turn_replay,
)
from triage.redecision import require

_TOOL = "kubernetes_tabular_query"
_NAME = ".metadata.name"
_FIRST = ".status.containerStatuses[0].restartCount"
_ALL = ".status.containerStatuses[*].restartCount"
# Restrict other columns to known scalar or comma-separated tokens in this corpus.
_ALLOWED = {
    _FIRST,
    _ALL,
    _NAME,
    ".metadata.creationTimestamp",
    ".metadata.ownerReferences[0].name",
    ".spec.nodeName",
    ".status.phase",
    ".status.startTime",
    ".status.podIP",
    '.status.conditions[?(@.type=="Ready")].status',
    ".spec.containers[*].image",
    ".spec.containers[0].image",
    *(f".spec.containers[0].resources.{path}" for path in ("requests.cpu", "limits.cpu", "limits.memory")),
    *(
        f".status.containerStatuses[{index}].{suffix}"
        for index in ("0", "*")
        for suffix in (
            "name",
            "ready",
            "lastState.terminated.reason",
            "lastState.terminated.exitCode",
            "state.running.startedAt",
            "state.waiting.reason",
        )
    ),
}


def projection(params, data):
    """A row with two zeros means two returned counters, not two known live containers."""
    require(query_review._classify("table", params, data) == "nonempty")
    paths = [c.partition(":")[2] for c in params["columns"].split(",")]
    if _FIRST not in paths and _ALL not in paths:
        return None
    require(set(paths) <= _ALLOWED and _NAME in paths and len(paths) == len(set(paths)))
    require((_FIRST in paths) != (_ALL in paths))
    first = _FIRST in paths
    rows = {}
    for row in data["rows"]:
        require(row.splitlines() == [row])
        parts = row.split()
        require(len(parts) == len(paths))
        name = parts[paths.index(_NAME)]
        require(re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", name) and name not in rows)
        counts = parts[paths.index(_FIRST if first else _ALL)].split(",")
        require(not first or len(counts) == 1)
        require(all(re.fullmatch(r"0|[1-9][0-9]{0,9}", n) and int(n) < 2**31 for n in counts))
        rows[name] = tuple(map(int, counts))
    return {
        "scope": "first" if first else "wildcard",
        "rows": rows,
        "spec_first": any(p.startswith(".spec.containers[0].") for p in paths),
        "names": any(
            p in paths for p in (".status.containerStatuses[0].name", ".status.containerStatuses[*].name")
        ),
    }


def tables(messages, calls, stats):
    saved = {call["tool_call_id"]: call for call in calls}
    require(len(saved) == len(calls))
    result = []
    for pos, req, msg in tool_coach._arrivals(messages, latest_only=False):
        if req["function"]["name"] != _TOOL:
            continue
        params = decision_columns.table_args(req)
        if (
            not params
            or params["kind"].lower() not in ("pod", "pods")
            or params.get("namespace") != "boutique"
        ):
            continue
        call = saved[req["id"]]
        state, body = turn_replay.visible_body(params, msg, _TOOL)
        require(
            state == "verified" and call["tool_name"] == _TOOL and type(call["result"].get("data")) is str
        )
        require(not tool_evidence.problem(call, params, msg, body.strip(), compare_archive=True))
        data = query_review._object(body)
        category = query_review._classify("table", params, data)
        stats[category] += 1
        if category != "nonempty":
            continue
        table = projection(params, data)
        if table:
            result.append({**pos, **table})
    return result


def prior(tables, name, turn):
    """An earlier issued call in this same parallel draft is not an earlier observation."""
    known = [t for t in tables if name in t["rows"] and t["visible_from"] <= turn]
    if not known:
        return "unknown"
    return "wildcard_seen" if any(t["scope"] == "wildcard" for t in known) else "first_only"


def run():
    pilots = archive.audit.pilots
    records = chain((pilots._tools(raw) for _, raw in pilots._verified()), archive.audit.archive._records())
    summary, categories, queries, rows = Counter(), Counter(), Counter(), Counter()
    by_service = {"business": Counter(), "loadgenerator": Counter()}
    for messages, calls in records:
        pages = archive._trace(messages, calls)
        checked = tables(messages, calls, categories)
        summary.update(traces=1, log_calls=len(pages), with_table=bool(checked))
        for table in checked:
            scope = table["scope"]
            queries[scope] += 1
            queries["with_names"] += table["names"]
            queries["first_alongside_spec_first"] += scope == "first" and table["spec_first"]
            for counts in table["rows"].values():
                rows[scope] += 1
                rows["multiple_counters"] += len(counts) > 1
                rows["nonzero"] += any(counts)
        multi = False
        for page in pages:
            if "losses" not in page:
                continue
            summary["checked_pages"] += 1
            if not page["multiple_containers"]:
                continue
            multi = True
            params = calls[page["call"] - 1]["result"]["params"]
            require(params["namespace"] == "boutique")
            name = params["pod_name"]
            group = "loadgenerator" if page["service"] == "loadgenerator" else "business"
            by_service[group][prior(checked, name, page["turn"])] += 1
        summary["with_multi"] += multi
    require(summary["traces"] == 63 and summary["log_calls"] == 1387)
    return {
        "records": summary,
        "pod_tables": categories,
        "projections": queries,
        "rows": rows,
        "prior_to_multi": by_service,
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
