"""Retrospective same-scope Service retry check. No prompt, proposal or dispatch."""

from __future__ import annotations

import re

from triage import holmes_io, query_review, table_dispatch


def _competition_scope(query):
    """Aliases can veto a match. They never establish one."""
    params = query.params
    kind = params["kind"].lower()
    namespace = params.get("namespace") or ""
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", namespace):
        # All-namespaces or uncertain scope might include the reviewed service.
        namespace = "boutique"
    field, label, pattern = (
        params.get(k) or "" for k in ("field_selector", "label_selector", "filter_pattern")
    )
    if kind in ("service", "svc"):
        kind = "services"
    if m := re.fullmatch(r"metadata\.name==([a-z0-9][a-z0-9.-]*)", field):
        field = "metadata.name=" + m[1]
    if m := re.fullmatch(r"([a-zA-Z0-9_./-]+)\s*==?\s*([a-zA-Z0-9_.-]*)", label.strip()):
        label = m[1] + "=" + m[2]
    return kind, namespace, field, label, pattern


def _eligible(query):
    params = query.params
    return (
        params.get("namespace") == "boutique"
        and params["kind"] == "services"
        and query_review._valid_query("table", params)
    )


def _changed_column(older, current):
    plan = table_dispatch._diagnostic(older)
    if not plan or plan[0] != "service_columns" or current.params["filter_pattern"] is not None:
        return None
    _, (_, column), repair, _ = plan
    columns = repair["columns"].split(",")
    alias, _, path = columns[column - 1].partition(":")
    if path != ".spec.selector.app":
        return None
    columns[column - 1] = alias + ":.metadata.labels.app"
    # Alias, all other columns, namespace, kind and both selectors must match.
    if holmes_io._same_json(current.params, {**repair, "columns": ",".join(columns)}):
        return column
    return None


def _at_draft(prefix, receipts):
    try:
        turn, queries = table_dispatch._inventory(prefix, all_tables=True)
        groups = {}
        for query in queries:
            groups.setdefault(_competition_scope(query), []).append(query)
        for current in queries:
            if current.turn != turn or not _eligible(current):
                continue
            same = groups[_competition_scope(current)]
            if sum(q.turn == turn for q in same) != 1 or len(same) < 2:
                continue
            prior = same[-2]
            if not _eligible(prior) or (len(same) >= 3 and same[-3].turn == prior.turn):
                continue
            source = receipts.get((prior.turn, prior.issued))
            if not source or source["visible_from"] > turn:
                continue
            if column := _changed_column(prior, current):
                yield {
                    "turn": turn,
                    "issued": current.issued,
                    "prior_issued": prior.issued,
                    "prior_turn": prior.turn,
                    "column": column,
                    "kind": "selector_to_service_label",
                }
    except table_dispatch._INVALID:
        return


def changes(messages, record):
    """Use only a previously confirmed column diagnostic and the current draft.

    A later malformed table must not invalidate a previously established change.
    """
    receipts = {(r["turn"], r["issued"]): r for r in record.get("column_checks", ()) if r["stage"] == "reply"}
    if not receipts:
        return []
    found = []
    for i, m in enumerate(messages):
        if m["role"] == "assistant" and any(
            q["function"]["name"] == "kubernetes_tabular_query" for q in m.get("tool_calls") or ()
        ):
            found.extend(_at_draft(messages[: i + 1], receipts))
    return found


def describe(change):
    return (
        f"第 {change['turn']} 轮 #{change['issued']} 的第 {change['column']} 列保留了原列名，"
        f"原请求 #{change['prior_issued']} 的路径指向选择器 app，本次改读 Service 自身的标签 app。"
        "这一列不能核实选择器。若仍需比对，查看 .spec.selector.app。"
    )
