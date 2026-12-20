"""Summarize the scope of a verified restart column. Never infer service health from a counter."""

from __future__ import annotations

import re

from triage import (
    decision_columns,
    query_review,
    tool_coach,
    tool_retry_context,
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


def _summary(position, request, reply):
    if (
        request["function"]["name"] != _TOOL
        or reply.get("name") != _TOOL
        or not tool_retry_context._plain(request, reply)
    ):
        return None
    params = decision_columns.table_args(request)
    if not params or params["kind"].lower() not in ("pod", "pods") or params.get("namespace") != "boutique":
        return None
    state, body = turn_replay.visible_body(params, reply, _TOOL)
    if state != "verified":
        return None
    data = query_review._object(body)
    effective = {"field_selector": None, "label_selector": None, "filter_pattern": None, **params}
    table = projection(effective, data)
    if not table:
        return None
    paths = [item.partition(":")[2] for item in effective["columns"].split(",")]
    path = _FIRST if table["scope"] == "first" else _ALL
    values = [n for counts in table["rows"].values() for n in counts]
    return {
        **position,
        "column": paths.index(path) + 1,
        "scope": table["scope"],
        "rows": len(table["rows"]),
        "counters": len(values),
        "nonzero": sum(n > 0 for n in values),
    }


def at_decision(messages):
    """Only inspect the current batch. Omit unsupported replies individually."""
    try:
        arrivals = tool_coach._arrivals(messages)
        notes = []
        for item in arrivals:
            try:
                if row := _summary(*item):
                    notes.append(row)
            except tool_coach._INVALID:
                continue
        return sorted(notes, key=lambda r: r["issued"])
    except tool_coach._INVALID:
        return []


def describe(row):
    """Only computed counts and a fixed description of this column, never an object identifier."""
    scope = "普通容器状态数组的第 1 项" if row["scope"] == "first" else "已返回的各项普通容器状态"
    return (
        f"请求 #{row['issued']} 第 {row['column']} 列读取{scope}的重启计数。"
        f"本表 {row['rows']} 行，共展示 {row['counters']} 个计数，其中 {row['nonzero']} 个大于零。"
    )
