"""Metadata seen on a later jq page, from the decision prefix alone.

This reader uses the messages only. It cannot attest to an archived object
or an object's UID. The archive audit retains its separate binding checks.
"""

from __future__ import annotations

from scripts import drift_followup, drift_metadata_followup, drift_metadata_rows
from triage import decision_drift, tool_coach

_SCOPE = ("namespace", "kind", "label_selector", "field_selector")


def _comparison(source, page):
    if source.args["kind"] != "replicasets" or source.state != "nonempty":
        return None
    try:
        rows = drift_metadata_rows._visible(source)
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    result = drift_metadata_rows._match(rows, page)
    if result["state"] != "compared":
        return None
    return {
        "original_rows": len(rows),
        "same_name_and_creation": result["same_name_and_creation"],
        "with_revision": result["with_revision"],
    }


def _page(source, read):
    if read.pos["turn"] < source.pos["visible_from"]:
        return None
    if any(source.args.get(key) != read.args.get(key) for key in _SCOPE):
        return None
    facts = drift_metadata_followup._values(read)
    if not facts or not facts["nonblank"]:
        return None
    item = {
        **read.pos,
        "prior_turn": source.pos["turn"],
        "prior_issued": source.pos["issued"],
        "prior_visible_from": source.pos["visible_from"],
        "resource": source.args["kind"],
        "table_filter": bool(source.args.get("filter_pattern")),
        "projection": facts,
    }
    if facts["named"] and (comparison := _comparison(source, read)):
        item["comparison"] = comparison
    return item


def trace(messages, checks):
    """Only a confirmed dotted-key issue and a later, verified receipt qualify."""
    origins = {(a["turn"], a["issued"]) for a in checks if a["kind"] == "metadata_path"}
    if not origins:
        return []
    sources, pages = [], []
    for pos, request, reply in tool_coach._arrivals(messages, latest_only=False):
        if (pos["turn"], pos["issued"]) in origins:
            if drift_metadata_followup._issue(pos, request) != "metadata_path":
                continue
            read = drift_followup._read(pos, request, reply)
            if (
                read
                and not read.problem
                and read.state in ("empty", "nonempty")
                and decision_drift._namespace(read.args.get("namespace"))
            ):
                sources.append(read)
        elif sources and request["function"]["name"] == "kubernetes_jq_query":
            read = drift_followup._read(pos, request, reply)
            if read and not read.problem and read.state == "nonempty":
                pages.extend(item for source in sources if (item := _page(source, read)))
    return pages


def describe(page):
    counts = page["projection"]
    field = "非空的发布版本注解" if page["resource"] == "replicasets" else "切片服务标签"
    names = "带对象名" if counts["named"] else "不带对象名"
    text = (
        f"第 {page['visible_from']} 轮看到 #{page['issued']} 的 jq 回包，"
        f"{counts['rows']} 行中有 {counts['nonblank']} 行读到{field}，{names}。"
    )
    if page["table_filter"]:
        text += "原表有整行筛选。"
    if counts["selected"]:
        text += "jq 另筛了对象。"
    if comparison := page.get("comparison"):
        text += (
            f"原表 {comparison['original_rows']} 行中，{comparison['same_name_and_creation']} 行同名且创建时间相同，"
            f"其中 {comparison['with_revision']} 行有版本号。未核对 UID。"
        )
    else:
        text += "未核实与原表逐行对应。"
    return text
