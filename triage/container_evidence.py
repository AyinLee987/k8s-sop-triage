"""Keep later Deployment jq snapshots separate from same-tool retries and missing-column checks."""

from __future__ import annotations

from triage import (
    container_projection,
    holmes_io,
    query_review,
    table_columns,
    tool_followup,
)


def _scope(params):
    return tuple(params[key] for key in ("kind", "namespace", "field_selector", "label_selector"))


def _links(raw, trace, sources):
    requests, replies = holmes_io.completed_tools(holmes_io.evidence_history(raw))
    prior, snapshots = [], []
    for row, pair in query_review._linked_queries(raw, trace):
        if not pair:
            continue
        params, body = pair
        kind, namespace, field, label = scope = _scope(params)
        if kind != "deployments" or namespace != "boutique" or "null" in (field, label):
            continue
        call = row["call"]
        if not tool_followup._verified(raw, requests, replies, call, params):
            continue
        if row["kind"] == "table":
            if call not in sources or row["category"] != "columns" or table_columns.needs_filter_check(params):
                continue
            plan = table_columns._plan(params, body)
            if plan and plan[0] == "container_index":
                prior.append((scope, call, row["visible_from"]))
        elif row["kind"] == "jq" and (summary := container_projection.summarize(params, body)):
            snapshots.append((scope, row, summary))
    links = []
    for scope, row, summary in snapshots:
        refs = sorted(n for key, n, visible in prior if key == scope and visible <= row["turn"])
        if not refs:
            continue
        pos = {k: row[k] for k in ("call", "turn", "visible_from")}
        links.append({**pos, "for_calls": refs, **summary})
    return sorted(links, key=lambda r: (r["visible_from"], r["turn"], r["call"]))


def links(raw, trace, sources):
    """Only verified column diagnostics from the current review can anchor a comparison."""
    if not sources:
        return []
    try:
        return _links(raw, trace, sources)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError, OverflowError):
        return []


def describe(link):
    refs = "、".join(f"#{n}" for n in link["for_calls"])
    title = (
        f"对照表格 {refs}，jq 查询 #{link['call']} 第 {link['turn']} 轮发出，第 {link['visible_from']} 轮可见。"
    )
    if not link["objects"]:
        return title + "查询返回空列表，无法核对容器。"
    identity = "含 UID 和资源版本" if link["with_versions"] else "缺少成对的 UID 和资源版本"
    return (
        title + f"按名称区分 {link['objects']} 个 Deployment，{identity}。"
        f"普通容器列表不足两项 {link['no_second']} 个，第二项有镜像 {link['second_visible']} 个，"
        f"第二项镜像缺失 {link['second_missing_image']} 个，列表未知 {link['unknown_array']} 个。"
        "仅反映补查返回，不能指认上次越界的对象。"
    )


def restrict(links, sources):
    """Retain only independently confirmed sources without copying evidence onto every hint."""
    result = []
    for link in links:
        refs = [n for n in link["for_calls"] if n in sources]
        if refs:
            result.append({**link, "for_calls": refs})
    return result
