"""Link a verified table index failure to later, ordered Deployment snapshots in a prefix."""

from __future__ import annotations

from triage import (
    container_projection,
    decision_columns,
    holmes_io,
    query_review,
    service_projection,
    tool_coach,
)


def _scope(params):
    return tuple(params[k] for k in ("kind", "namespace", "field_selector", "label_selector"))


def _source(pos, request, reply, checks):
    column = decision_columns.container_column(request, reply)
    if column is None or not any(holmes_io._same_json(c, {**pos, "column": column}) for c in checks):
        return None
    params = decision_columns.table_args(request)
    if not query_review._valid_query("table", params) or params["filter_pattern"]:
        return None
    scope = _scope(params)
    return scope if "null" not in scope else None


def trace(messages, checks):
    """Keep one link per source and page. Recheck both replies without consulting the archive."""
    checks = list(checks)
    if not checks:
        return []
    sources, pages = [], []
    for pos, request, reply in tool_coach._arrivals(messages, latest_only=False):
        if request["function"]["name"] == "kubernetes_tabular_query":
            if scope := _source(pos, request, reply, checks):
                sources.append((pos, scope))
        elif sources and (page := service_projection.visible_jq(request, reply)):
            params, data = page
            summary = container_projection.summarize(params, data)
            if summary is None:
                continue
            for prior, scope in sources:
                if prior["visible_from"] <= pos["turn"] and scope == _scope(params):
                    pages.append(
                        {
                            "prior_turn": prior["turn"],
                            "prior_issued": prior["issued"],
                            "prior_visible_from": prior["visible_from"],
                            **pos,
                            **summary,
                        }
                    )
    return pages


def describe(page):
    text = (
        f"第 {page['visible_from']} 轮看到 #{page['issued']} 的 jq 回包，共 {page['objects']} 个 Deployment。"
    )
    if page["objects"]:
        text += (
            f"普通容器列表不足两项 {page['no_second']} 个，"
            f"第二项有镜像 {page['second_visible']} 个，"
            f"第二项缺少镜像 {page['second_missing_image']} 个，"
            f"列表未知 {page['unknown_array']} 个。"
        )
    else:
        text += "空列表无法核对容器。"
    return text + "仅凭补查页不能指认原先越界的对象。"
