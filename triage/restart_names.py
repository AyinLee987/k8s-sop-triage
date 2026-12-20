"""Opt-in, local Pod column preview. Never send it or attach later state to an older Pod."""

from __future__ import annotations

import re

from triage import (
    decision_columns,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)
from triage import (
    restart_coverage as coverage,
)
from triage.redecision import require

_NAMES = ".status.containerStatuses[*].name"
_LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
_INSERT = f"STATUS_NAMES:{_NAMES},STATUS_RESTARTS:{coverage._ALL}"


def _parts(req):
    params = decision_columns.table_args(req)
    require(params and params["kind"].lower() in ("pod", "pods") and params.get("namespace") == "boutique")
    # Both the headers and the width change, so a text filter can select a different set of rows.
    require(params.get("filter_pattern") in (None, ""))
    fields = params["columns"].split(",")
    aliases = [item.partition(":")[0] for item in fields]
    paths = [item.partition(":")[2] for item in fields]
    require(len(set(paths)) == len(paths) and set(paths) <= coverage._ALLOWED and coverage._NAME in paths)
    require(len(set(aliases)) == len(fields) and all(decision_columns._ALIAS.fullmatch(a) for a in aliases))
    require(len(fields) <= 64 and len(params["columns"]) <= 4096)
    return params, fields, aliases, paths


def preview(req):
    """Return a private, alternative parameter set. Never mutate a request or reuse an old tool ID."""
    try:
        params, fields, aliases, paths = _parts(req)
        require(coverage._FIRST in paths and coverage._ALL not in paths and _NAMES not in paths)
        require(not {"STATUS_NAMES", "STATUS_RESTARTS"}.intersection(aliases))
        fields[paths.index(coverage._FIRST)] = _INSERT
        columns = ",".join(fields)
        require(len(fields) < 64 and len(columns) <= 4096)
        return {**params, "columns": columns}
    except tool_coach._INVALID:
        return None


def count(req, reply, *, pod, container):
    """Return one observed counter on the *same* page, or None. A zero says nothing about older Pods."""
    try:
        params, _, _, paths = _parts(req)
        require(_NAMES in paths and coverage._ALL in paths and coverage._FIRST not in paths)
        require(type(req["id"]) is str and req["id"].strip() and reply["tool_call_id"] == req["id"])
        require(
            reply["role"] == "tool"
            and reply["name"] == coverage._TOOL
            and tool_retry_context._plain(req, reply)
        )
        state, body = turn_replay.visible_body(params, reply, coverage._TOOL)
        require(state == "verified")
        data = query_review._object(body)
        parsed = coverage.projection(
            {"field_selector": None, "label_selector": None, "filter_pattern": None, **params}, data
        )
        require(parsed and parsed["scope"] == "wildcard")
        found = None
        for row in data["rows"]:
            cells = row.split()
            name = cells[paths.index(coverage._NAME)]
            names = cells[paths.index(_NAMES)].split(",")
            counts = parsed["rows"][name]
            require(len(names) == len(counts) == len(set(names)) and all(_LABEL.fullmatch(n) for n in names))
            if name == pod and container in names:
                found = counts[names.index(container)]
        return found
    except tool_coach._INVALID:
        return None
