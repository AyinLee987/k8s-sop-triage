"""Locate one assertion and one possible source before submission, without inferring causality."""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    decision_columns,
    dispatch_review,
    query_review,
    restart_coverage,
    tool_coach,
    turn_replay,
)

# Counted claims must agree with the number of distinct rows. Don't combine fields.
_WIDE = re.compile(
    r"(?:^|[，；、。])[ \t]*(?:(?P<count>[1-9][0-9]{0,5})[ \t]*个[ \t]*Pod[ \t]*restartCount[ \t]*全(?:为)?[ \t]*0"
    r"|(?:(?:所有|全部)[ \t]*Pod|Pod[ \t]*全(?:部)?)(?:[ \t]*(?:Running/)?Ready(?:、|[ \t]*且))?"
    r"[ \t]*restartCount[ \t]*(?:=[ \t]*)?0)(?=[ \t]*(?:[，、。；）]|\Z))",
    re.ASCII | re.IGNORECASE,
)
_GUARDS = re.compile(
    r"""["'“”‘’「」『』?？\x60\r\n]|无法|不能|并非|不是|不足|不代表|不等于|未核|未必|未确认|未证|不确定|不能排除"""
    r"|可能|是否|假设|如果|即使|引用|原话|转述|声称|据称|猜测|存疑|待查|有误|不成立|不正确|误判|未见"
    r"|不一定|并不|不应|未证明|尚需|待核|尚未|只统计|仅统计|尚不|何以|未查|未验证|未经|限于|引述|假如"
    r"|不准确|不严谨|未必正确|本列|该列|这一列|表中|表内|表格显示|投影|按列|所示|所列|可见项|有待确认"
    r"|首(?:个|项)|第一|第\s*1|只(?:看|取|读|查|指|展示)|仅(?:看|取|读|查|指|展示|限)|\[\s*0\s*\]|containerStatuses",
    re.IGNORECASE,
)


def _fields(report):
    for i, item in enumerate(report.get("not_causes", [])):
        yield f"not_causes.{i}.why", item.get("why", "")
    for i, item in enumerate(report["root_causes"]):
        values = item.get("evidence", [])
        if type(values) is not list:
            raise ValueError
        for j, value in enumerate(values):
            yield f"root_causes.{i}.evidence.{j}", value


def _separate_table(params, reply):
    """A whole status object can include counters even if the query never spells out the key."""
    state, body = turn_replay.visible_body(params, reply, "kubernetes_tabular_query")
    if state != "verified" or "restartcount" in body.lower():
        return False
    if params["kind"].lower() not in ("pod", "pods"):
        return True
    # A known scalar such as phase or ready doesn't project an entire status.
    return all(col.partition(":")[2] in restart_coverage._ALLOWED for col in params["columns"].split(","))


def _source(history, count):
    turns, _ = dispatch_review._inventory(history, complete=True)
    returned = {
        msg["tool_call_id"]: n for n, msg in enumerate((m for m in history if m["role"] == "tool"), 1)
    }
    table = None
    for pos, req, msg in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        if fn["name"] in ("fetch_skill", "fetch_pod_logs", "boutique_pod_metrics"):
            continue
        if fn["name"] == "kubernetes_jq_query":
            params = query_review._object(fn["arguments"])
            if not params:
                return None
            state, body = turn_replay.visible_body(params, msg, fn["name"])
            if state != "verified" or any(
                key in params["jq_expr"].lower() or key in body.lower()
                for key in ("restartcount", "containerstatuses")
            ):
                return None
            continue
        params = decision_columns.table_args(req)
        if not params:
            return None
        if "restartcount" not in params["columns"].lower():
            if not _separate_table(params, msg):
                return None
            continue
        if table or any(
            params.get(k) not in (None, "") for k in ("label_selector", "field_selector", "filter_pattern")
        ):
            return None
        summary = restart_coverage._summary(pos, req, msg)
        if not summary or summary["scope"] != "first" or summary["nonzero"]:
            return None
        if count and int(count) != summary["rows"]:
            return None
        table = {**summary, "returned": returned[req["id"]]}
    return (turns + 1, table) if table else None


def review(history, pending):
    """Use the visible, complete prefix and one pending report only. No grading or edits."""
    try:
        if not (report := cart_claim._report(pending)):
            return None
        hits = ((path, text, m) for path, text in _fields(report) for m in _WIDE.finditer(text))
        first = next(hits, None)
        if first is None or next(hits, None) is not None:
            return None
        field, text, match = first
        if _GUARDS.search(text) or not (source := _source(history, match["count"])):
            return None
        turn, table = source
        return {"version": 1, "state": "scope_only", "turn": turn, "field": field, "table": table}
    except dispatch_review._INVALID:
        return None


def describe(note):
    row = note["table"]
    return (
        f"请核对第 {note['turn']} 轮 {note['field']} 的重启计数范围。"
        f"可对照第 {row['turn']} 轮请求 #{row['issued']}、回包 #{row['returned']}，第 {row['visible_from']} 轮起可见。"
        f"第 {row['column']} 列只读每个 Pod 普通容器状态的第 1 项，{row['rows']} 行都是 0。"
        "若指全部普通容器，仅凭此表无法确认，请核对其他状态项。"
    )
