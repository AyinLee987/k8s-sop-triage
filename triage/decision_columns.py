"""Locate definite kubectl v0.36.1 column parse failures, without evaluating input.

Output positions and categories only. A valid numeric index may fail on an
individual object and is never grounds for a draft finding. A second bad
column is independent evidence, not a claim the printer got to that column.
"""

from __future__ import annotations

import re

from triage import (
    query_review,
    table_columns,
    tool_coach,
    tool_retry_context,
    turn_replay,
)

_TOOL = "kubernetes_tabular_query"
# Restrict the whole projection: no unions, arbitrary filters, braces,
# ambiguous aliases or backslashes except for a literal escaped dot.
_ALIAS = re.compile(r"[A-Za-z0-9_.-]+")
_FIELD = r"\.[A-Za-z_][A-Za-z0-9_/-]*(?:\\\.[A-Za-z0-9_/-]+)*"
_ORDINARY = re.compile(rf"(?:{_FIELD}(?:\[(?:\*|-?[0-9]{{1,6}})\])?)+")
_WRAPPED = re.compile(r"\[(?:\.[A-Za-z_][A-Za-z0-9_-]*(?:\[(?:\*|[0-9]{0,6})\])?)+\]")
_QUOTED = re.compile(r'(?:\.[A-Za-z_][A-Za-z0-9_-]*)+\["[A-Za-z0-9_./-]+"\]')
_OPTIONAL = dict.fromkeys(("namespace", "label_selector", "field_selector", "filter_pattern"))


# kubectl v1.36.1 prints only item zero here. These paths can coexist
# with a parse failure elsewhere. Never rewrite them as wildcards.
_PORT_FIRST = {".spec.ports[]" + tail for tail in ("", ".name", ".port", ".protocol", ".targetPort")}


def _projection(text, *, kind=None):
    if not isinstance(text, str) or len(text) > 4096:
        return None
    seen, problems = set(), []
    fields = text.split(",")
    if len(fields) > 64:
        return None
    for index, part in enumerate(fields, 1):
        alias, sep, path = part.partition(":")
        if not sep or alias in seen or not _ALIAS.fullmatch(alias):
            return None
        seen.add(alias)
        if _ORDINARY.fullmatch(path) or (kind == "services" and path in _PORT_FIRST):
            continue
        if _WRAPPED.fullmatch(path):
            reason = "wrapped_path"
        elif _QUOTED.fullmatch(path):
            reason = "quoted_key"
        else:
            return None
        problems.append({"column": index, "reason": reason})
    return problems


def table_args(req):
    fn = req["function"]
    if fn["name"] != _TOOL or not tool_retry_context._plain(req, {}):
        return None
    sent = query_review._object(fn["arguments"])
    if not sent or not query_review._valid_query("table", {**_OPTIONAL, **sent}):
        return None
    return sent


def _draft(req):
    if (sent := table_args(req)) and (problems := _projection(sent["columns"], kind=sent["kind"])):
        return sent, problems
    return None


def diagnostic(req, reply, sent, category):
    if reply.get("name") != _TOOL or not tool_retry_context._plain(req, reply):
        return None
    state, text = turn_replay.visible_body(sent, reply, _TOOL)
    if state != "verified":
        return None
    data = query_review._object(text)
    if query_review._classify("table", {**_OPTIONAL, **sent}, data) != category or data["header"] is not None:
        return None
    return data["stderr"]


def container_candidate(req):
    """Keep eligible requests pending without raising a draft warning."""
    if (sent := table_args(req)) and sent["kind"] == "deployments" and (plan := table_columns._columns(sent)):
        return sent, plan[1][0]
    return None


def container_column(req, reply):
    """Only one indexed column can explain this exact error on a one-element list."""
    if candidate := container_candidate(req):
        sent, column = candidate
        error = table_columns._ERRORS["deployments"]
        if diagnostic(req, reply, sent, "columns") in (error, error + "\n", error + "\r\n"):
            return column
    return None


def container_receipts(history):
    for pos, req, reply in tool_coach._arrivals(history):
        if column := container_column(req, reply):
            yield {**pos, "column": column}


def describe_container(column):
    return (
        f"第 {column} 列读取第二个普通容器的镜像时越界，至少一个对象只有一个普通容器。"
        "先按对象核对容器名称和镜像。"
    )


def _first_diagnostic(req, reply, sent, first):
    """The printer stops at the first invalid index. Ignore any unrelated diagnostic."""
    expr = sent["columns"].split(",")[first - 1].split(":", 1)[1]
    part = expr.partition("[")[2].partition("]")[0]
    error = "error: invalid array index " + part
    return diagnostic(req, reply, sent, "columns") in (error, error + "\n", error + "\r\n")


def checks(history, turn, drafts):
    """A prior reply cannot grant, retract or move a draft finding."""
    for pos, req, reply in tool_coach._arrivals(history):
        if pos["visible_from"] != turn or not (claim := _draft(req)):
            continue
        sent, problems = claim
        first = problems[0]["column"]
        if _first_diagnostic(req, reply, sent, first):
            yield {"stage": "reply", **pos, "column": first}
    for issued, req in drafts:
        if claim := _draft(req):
            yield {
                "stage": "draft",
                "turn": turn,
                "issued": issued,
                "kind": "invalid_column_path",
                "prior": [],
                "problems": claim[1],
            }
