"""Retrospective same-scope Service retry check. No prompt, proposal or dispatch."""

from __future__ import annotations

from triage import holmes_io, table_dispatch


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
        turn, queries = table_dispatch._inventory(prefix)
        for current in queries:
            if current.turn != turn or current.params["kind"] != "services":
                continue
            same = [q for q in queries if q.scope == current.scope]
            if sum(q.turn == turn for q in same) != 1 or len(same) < 2:
                continue
            prior = same[-2]
            if len(same) >= 3 and same[-3].turn == prior.turn:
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
