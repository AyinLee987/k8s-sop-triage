"""Link a verified table index failure to later Deployment evidence in a prefix."""

from __future__ import annotations

from triage import (
    container_fields,
    container_projection,
    decision_columns,
    holmes_io,
    query_review,
    service_projection,
    tool_coach,
)


def _scope(params):
    return tuple(params.get(k) for k in ("kind", "namespace", "field_selector", "label_selector"))


def _source(pos, request, reply, checks):
    finding = decision_columns.container_finding(request, reply)
    if not finding or not any(holmes_io._same_json(c, {**pos, **finding}) for c in checks):
        return None
    params = decision_columns.table_args(request)
    # container_finding already checked the raw echo and explicit scope.
    # Omitted defaults are allowed only for the new direct projection.
    scope = _scope(params)
    if params.get("filter_pattern") or "null" in scope:
        return None
    return scope, query_review._valid_query("table", params)


def trace(messages, checks):
    """Keep one link per source and page. Recheck both replies without consulting the archive."""
    checks = list(checks)
    if not checks:
        return []
    sources, pages = [], []
    for pos, request, reply in tool_coach._arrivals(messages, latest_only=False):
        if request["function"]["name"] == "kubernetes_tabular_query":
            if source := _source(pos, request, reply, checks):
                sources.append((pos, *source))
        elif sources and (page := service_projection.visible_jq(request, reply)):
            params, data = page
            summary = container_projection.summarize(params, data)
            ordered = summary is not None
            if not ordered:
                summary = container_fields.summarize(params, data)
                if summary is None:
                    continue
            for prior, scope, complete in sources:
                if ordered and not complete:
                    continue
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


def latest(history, first, turn):
    """Read only this completed batch, restricted to previously verified first errors."""
    checks = [
        {
            "turn": v["turn"],
            "issued": v["issued"],
            "visible_from": v["verified_from"],
            "column": v["column"],
            **({"field": v["field"]} if "field" in v else {}),
        }
        for v in first
        if v["kind"] == "container_index" and v["verified_by"] == "reply" and v["verified_from"] <= turn
    ]
    if not checks:
        return []
    return [p for p in trace(history, checks) if p["turn"] == turn and p["visible_from"] == turn + 1]


def describe(page):
    text = (
        f"第 {page['visible_from']} 轮看到 #{page['issued']} 的 jq 回包，共 {page['objects']} 个 Deployment。"
    )
    if page.get("projection") == "second_fields" and page["objects"]:
        text += (
            f"第二项名称和镜像均可见 {page['second_visible']} 个，"
            f"仅名称可见 {page['second_missing_image']} 个，"
            f"两项均空、是否有第二个容器未知 {page['second_unknown']} 个。"
        )
    elif page["objects"]:
        text += (
            f"普通容器列表不足两项 {page['no_second']} 个，"
            f"第二项有镜像 {page['second_visible']} 个，"
            f"第二项缺少镜像 {page['second_missing_image']} 个，"
            f"列表未知 {page['unknown_array']} 个。"
        )
    else:
        text += "空列表无法核对容器。"
    return text + "仅凭补查页不能指认原先越界的对象。"
