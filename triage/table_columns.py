"""Closed table column edits backed by a verified diagnostic. No execution of stored expressions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from triage import holmes_io, table_evidence

_PORTS = "[.spec.ports[].port]"
_APP = "[.spec.selector.app]"
_LABEL = '.metadata.labels["kubernetes.io/service-name"]'
_IMAGE = ".spec.template.spec.containers[1].image"
_FIRST = ".spec.template.spec.containers[0].image"
_REPAIR = {
    _PORTS: ".spec.ports[*].port",
    _APP: ".spec.selector.app",
    # kubectl printer control for comparing old results only. The pinned
    # Holmes tabular tool directs dotted and slashed label keys to jq.
    _LABEL: r".metadata.labels.kubernetes\.io/service-name",
}
_CASES = {
    "services": ("service_columns", [_PORTS, _APP]),
    "endpointslices": ("service_label", [_LABEL]),
    "deployments": ("container_index", [_IMAGE]),
}
_ERRORS = {
    "services": "error: invalid array index .spec.ports[",
    "endpointslices": 'error: invalid array index "kubernetes.io/service-name"',
    "deployments": "error: array index out of bounds: index 1, length 1",
}
_SIMPLE = re.compile(r"(?:\.[A-Za-z_][A-Za-z0-9_-]*)+")


@dataclass(frozen=True)
class Proposal:
    summary: dict
    params: dict | None = field(default=None, repr=False)


FILTER_NOTE = "文本筛选作用于整行，恢复列可能改变匹配的行。先核对筛选意图，并按对象名称确认结果。"


LABEL_ADVICE = (
    "Holmes 27c623e 的表格工具说明不支持这个服务标签键。"
    "若需要标签值，请在可用时用 kubernetes_jq_query 按原范围读取完整键名，按切片名核对。"
    "若有整行筛选，请先确认要保留哪些对象。"
)


def preview(issue, comparison):
    """An in-memory kubectl comparison is not necessarily a supported Holmes request."""
    return comparison if issue == "service_columns" else None


def needs_filter_check(params):
    """Even unchanged text can select different objects after a projection change."""
    return bool(params and params["filter_pattern"])


def _plan(params, body):
    if body["header"] is not None:
        return None
    error = body["stderr"].removesuffix("\n").removesuffix("\r")
    if _ERRORS.get(params["kind"]) != error:
        return None
    return _columns(params)


def _columns(params):
    """Match only the complete projection. This alone never proves a diagnostic."""
    if len(params["columns"]) > 4096 or params["kind"] not in _CASES:
        return None
    issue, required = _CASES[params["kind"]]
    names, found, selected, kept, revised = set(), [], [], [], []
    for index, part in enumerate(params["columns"].split(","), 1):
        alias, sep, expr = part.partition(":")
        if not sep or alias in names or not re.fullmatch(r"[A-Za-z0-9_.-]+", alias):
            return None
        names.add(alias)
        if expr in required:
            selected.append(index)
            found.append(expr)
            if expr in _REPAIR:
                revised.append(alias + ":" + _REPAIR[expr])
        elif issue == "service_columns" and expr == _REPAIR[_APP]:
            # Dropping a duplicate column would leave its projection visible.
            return None
        elif _SIMPLE.fullmatch(expr) or (issue == "container_index" and expr == _FIRST):
            kept.append(part)
            revised.append(part)
        else:
            return None
    if found != required:
        return None
    # Wildcard results can collapse missing elements. Do not infer the
    # identity of the second container from the second displayed image.
    draft = None if issue == "container_index" else {**params, "columns": ",".join(revised)}
    return issue, selected, draft, {**params, "columns": ",".join(kept)}


def _later(tables, visible, draft, reduced):
    links = []
    for row, params, _ in tables:
        if row["category"] != "nonempty" or row["turn"] < visible:
            continue
        if draft is not None and holmes_io._same_json(params, draft):
            relation = "repaired"
        elif holmes_io._same_json(params, reduced):
            relation = "dropped"
        else:
            continue
        link = {k: row[k] for k in ("call", "turn", "visible_from", "count")}
        links.append({**link, "relation": relation})
    return sorted(links, key=lambda r: (r["visible_from"], r["turn"], r["call"]))


def proposals(raw):
    """Keep full argument copies private. Return only exact controls, never guess an unknown projection."""
    try:
        tables = table_evidence.tables(raw)
        plans = []
        for row, params, data in tables:
            if row["category"] != "columns" or not (plan := _plan(params, data)):
                continue
            issue, positions, comparison, reduced = plan
            draft = preview(issue, comparison)
            info = {k: row[k] for k in ("call", "turn", "visible_from")}
            info.update(
                issue=issue,
                columns=positions,
                action="preview" if draft else "manual",
                later=_later(tables, row["visible_from"], comparison, reduced),
            )
            if issue == "service_label" and needs_filter_check(params):
                info["text_filter"] = True
            plans.append(Proposal(info, draft))
        return sorted(plans, key=lambda p: (p.summary["turn"], p.summary["call"]))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        return []


def inspect(raw):
    if plans := proposals(raw):
        return {"version": 1, "rows": [p.summary for p in plans]}
    return None


_ADVICE = {
    "service_columns": "端口列把路径当成数组下标。按端口列表逐项读取端口号，选择器列直接读取 app。两列都需调整。",
    "service_label": LABEL_ADVICE,
    "container_index": "读取第二个容器镜像时，至少一处数组只有一个元素。先按容器名核实，不能改取第一个镜像。",
}


def describe(row):
    positions = "、".join(str(i) for i in row["columns"])
    text = f"第 {positions} 列。{_ADVICE[row['issue']]}"
    for other in row["later"]:
        text += (
            f" #{other['call']} 第 {other['turn']} 轮发出，第 {other['visible_from']} 轮可见，"
            f"返回 {other['count']} 行。"
        )
        if other["relation"] == "dropped":
            text += "只删去了上述列，未展示这些列的值。"
        elif row["issue"] == "service_label":
            text += "列定义与 kubectl 转义写法一致，仍需核实目标单元格。"
        else:
            text += "列定义与修正稿一致，仍需检查目标单元格有无实际值。"
    return text


def markdown(view):
    lines = ["## 表格列的核对", ""]
    for row in view["rows"]:
        lines.append(f"- 第 {row['turn']} 轮 #{row['call']}，第 {row['visible_from']} 轮可见。{describe(row)}")
    return "\n".join(lines) + "\n"
