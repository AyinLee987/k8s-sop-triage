"""Compare a verified selector failure with later visible tables, never their intent."""

from __future__ import annotations

from triage import (
    decision_columns,
    decision_selectors,
    holmes_io,
    query_review,
    table_literals,
    tool_coach,
    tool_retry_context,
    turn_replay,
)

_TOOL = "kubernetes_tabular_query"


def _source(pos, req, reply, sent, checks):
    receipt = {"stage": "reply", **pos, "field": "field_selector"}
    return (
        sent.get("field_selector") == "null"
        and sent.get("filter_pattern") in (None, "", "null")
        and any(holmes_io._same_json(check, receipt) for check in checks)
        and decision_selectors._matches(req, reply, sent)
    )


def _later(req, reply, sent, params):
    if reply.get("name") != _TOOL or not tool_retry_context._plain(req, reply):
        return None
    # Bind the exact echo before applying defaults for omitted optional keys.
    state, text = turn_replay.visible_body(sent, reply, _TOOL)
    if state != "verified":
        return None
    data = query_review._object(text)
    if query_review._classify("table", params, data) != "nonempty" or data["stderr"] is not None:
        return None
    # A success envelope with known-invalid or unsupported columns cannot
    # resolve a selector error. This check never retracts an earlier finding.
    if decision_columns._projection(params["columns"], kind=params["kind"]) != []:
        return None
    return data


def _row(pos, category, count):
    # table_literals uses 'call' to sort. Here it always means issue order.
    return {
        "call": pos["issued"],
        "turn": pos["turn"],
        "visible_from": pos["visible_from"],
        "category": category,
        "count": count,
    }


def trace(messages, checks):
    """Recheck the exact receipt, then compare each page independently."""
    checks = [c for c in checks if c.get("stage") == "reply"]
    if not checks:
        return []
    sources, later = [], []
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        if not (sent := decision_columns.table_args(req)) or sent.get("namespace") != "boutique":
            continue
        params = {**decision_columns._OPTIONAL, **sent}
        if _source(pos, req, reply, sent, checks):
            sources.append((pos, params))
        elif sources and (data := _later(req, reply, sent, params)):
            later.append((_row(pos, "nonempty", data["count"]), params, data))
    pages = []
    for prior, params in sources:
        for item in table_literals._comparisons(_row(prior, "selector", 0), params, later):
            pages.append(
                {
                    "prior_turn": prior["turn"],
                    "prior_issued": prior["issued"],
                    "prior_visible_from": prior["visible_from"],
                    "issued": item.pop("call"),
                    **item,
                }
            )
    return pages


def describe(page):
    cleared = page["cleared"]
    note = (
        f"第 {page['visible_from']} 轮看到 #{page['issued']} 的表格回包，"
        f"清空了 {'、'.join(cleared)}，返回 {page['count']} 行。"
    )
    if "label_selector" in cleared:
        note += "去掉标签条件可能扩大对象范围。"
    if not page["same_columns"]:
        note += "展示列也改变了，无法按原列对照。"
    elif page["matching_rows"] is not None:
        note += f"展示列相同，这次可见的行中有 {page['matching_rows']} 行含小写 null。"
    else:
        note += "展示列相同。"
    return note + "不能据此还原原查询的对象列表。"
