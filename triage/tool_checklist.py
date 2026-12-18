"""Private, retrospective checklist for supported tool failures. Never execute or publish a request."""

from __future__ import annotations

from triage import (
    container_evidence,
    endpoint_repair,
    log_arguments,
    log_filter_guard,
    query_review,
    table_columns,
    tool_followup,
    tool_localization,
    trajectory,
)
from triage import (
    query_arguments as argument_review,
)


def _blank(state):
    return {
        "version": 1,
        "state": state,
        "first": [],
        "first_visible": [],
        "first_preview": [],
        "rows": [],
        "reply_links": [],
    }


def _links(rows):
    links = {}
    for row in rows:
        for item in row["followups"]:
            number = item["call"]
            entry = links.setdefault(
                number,
                {
                    "call": number,
                    "turn": item["turn"],
                    "visible_from": item["visible_from"],
                    "for_calls": [],
                },
            )
            if entry["turn"] != item["turn"] or entry["visible_from"] != item["visible_from"]:
                raise ValueError("conflicting evidence coordinates")
            entry["for_calls"].append(row["call"])
    for link in links.values():
        link["for_calls"] = sorted(set(link["for_calls"]))
    return sorted(links.values(), key=lambda r: (r["visible_from"], r["turn"], r["call"]))


def _inspect(raw):
    found = tool_localization.locate(raw)
    if not found["hits"]:
        return _blank(found["state"])
    reviewed = tool_followup._audit(raw, found)
    trace = trajectory.review(raw)
    logs = {r["call"]: r for r in (log_arguments.inspect(raw, trace) or {}).get("rows", [])}
    plans = {
        p.summary["call"]: p.summary["edits"]
        for p in endpoint_repair.proposals(raw, trace)
        if p.params is not None and p.summary["action"] == "draft"
    }
    rows = reviewed["rows"]
    columns = {}
    if any(row["code"] == "columns" for row in rows):
        columns = {p.summary["call"]: p for p in table_columns.proposals(raw)}
    for row in rows:
        number = row["call"]
        matched_columns = False
        if row["code"] == "columns" and number in columns:
            proposal = columns[number]
            info = proposal.summary
            row["column_review"] = info
            if info.get("text_filter") or table_columns.needs_filter_check(proposal.params):
                # Keep the original comparison and any later evidence. Do not recommend that edit.
                row.update(action="verify", text_filter=True, edits=[])
                continue
            edits = [info["issue"]] if info["action"] == "preview" else []
            matched_columns = any(link["relation"] == "repaired" for link in info["later"])
        elif row["code"].startswith("log_"):
            row["field"] = logs[number]["field"]
            if warning := logs[number].get("filter_warning"):
                row.update(filter_warning=warning, edits=[], action="verify")
                continue
            edits = ["quote_value"] if row["code"] == "log_unquoted" else []
        else:
            edits = plans.get(number, [])
        row["edits"] = edits
        if matched_columns or row["status"] in ("exact", "fields"):
            # Same parameters and a valid page do not establish that the
            # particular event or object of interest was present.
            row["action"] = "verify"
        else:
            row["action"] = "preview" if edits else "manual"
    previews = [row for row in rows if row["action"] == "preview"]
    view = {
        "version": 1,
        "state": reviewed["state"],
        "first": [r["call"] for r in found["first"]],
        "first_visible": [r["call"] for r in found["first_visible"]],
        "first_preview": [r["call"] for r in tool_localization._first(previews, "turn")],
        "rows": rows,
        "reply_links": _links(rows),
    }
    sources = {row["call"] for row in rows if row.get("column_review", {}).get("issue") == "container_index"}
    if links := container_evidence.links(raw, trace, sources):
        view["container_links"] = links
    return view


def inspect(raw, *, query_arguments=False):
    try:
        view = _inspect(raw)
    except (ValueError, KeyError, IndexError, AttributeError, TypeError, RecursionError, OverflowError):
        view = _blank("abstain")
    if query_arguments:
        # A malformed request can be the only error and precede every v1 hit.
        view["query_arguments"] = argument_review.inspect(raw)
    return view


_NAMES = {
    "log_unquoted": "日志参数缺引号",
    "log_missing_value": "日志参数缺值",
    "jq_index": "把地址字符串当成对象",
    "jq_iterate": "遍历到了空值",
    "columns": "列的数组下标报错",
    "selector": "选择器报错",
    "jq_syntax": "查询语法报错",
}
_EDITS = {
    "drop_ip": "直接读取地址字符串",
    "slice_ports": "从每个端点所属切片取端口",
    "preserve_missing": "端口缺值时保留空值",
}
_ACTIONS = {"verify": "核实目标", "preview": "预览修正", "manual": "人工核对"}
_FIELDS = {"addresses": "地址", "ports": "端口"}


def _ids(numbers):
    return "、".join(f"#{n}" for n in numbers)


def _advice(row):
    if warning := row.get("filter_warning"):
        return log_filter_guard.describe(warning)
    if "column_review" in row:
        note = table_columns.describe(row["column_review"])
        return note + table_columns.FILTER_NOTE if row.get("text_filter") else note
    if row["action"] == "manual":
        if row["code"] == "log_missing_value":
            return f"先确认 {row['field']} 的意图，不根据后续请求代填。"
        return query_review.ADVICE[row["code"]]
    if row["action"] == "verify":
        if row["code"] == "log_unquoted":
            return "补查参数匹配。核对目标请求、时间和日志正文，同样参数可能返回另一条记录。"
        match = "修正稿匹配" if row["status"] == "exact" else "查询不同，基础字段已出现"
        if "ports" in row["targets"]:
            return match + "。此处只核对数字端口，不能证明流量实际到达。端口名、协议和原始对象须按原查询分别核实。"
        return match + "。核对切片、目标对象与就绪标记，字段存在不能证明流量实际到达。"
    if row["code"] == "log_unquoted":
        return f"仅给 {row['field']} 的值补双引号。保留其余条件，再核对查询范围。"
    return "，".join(_EDITS[e] for e in row["edits"]) + "。"


def _evidence(row, reply):
    if "targets" not in row:
        changed = "、".join(reply["changed"])
        if row["status"] == "unknown_value":
            return "缺失值无法核对" + (f"，另改 {changed}" if changed else "")
        return "参数匹配，需核对目标行" if reply["exact"] else f"另改 {changed}"
    message = "有" + "和".join(_FIELDS[field] for field in reply["fields"])
    missing = [_FIELDS[f] for f in row["targets"] if f not in reply["fields"]]
    if missing:
        message += "，缺" + "和".join(missing)
    if reply["ready_label"]:
        message += "，ready 别名不能证明已筛选就绪端点"
    return message


def markdown(view):
    body = _checklist(view)
    if "query_arguments" in view:
        return body + "\n" + argument_review.markdown(view["query_arguments"])
    return body


def _checklist(view):
    lines = ["## 工具错误与补查清单", ""]
    if view["state"] != "ready":
        return "\n".join([*lines, "轨迹或报告无法核验，本次跳过。", ""])
    if not view["rows"]:
        if "query_arguments" in view:
            return "\n".join([*lines, "常规清单没有命中，查询参数另列。", ""])
        return "\n".join([*lines, "没有定位到受支持的工具错误。", ""])
    lines.append(f"最早发出 {_ids(view['first'])}，最早看到报错 {_ids(view['first_visible'])}。")
    if view["first_preview"]:
        lines.append(f"可预览修正的调用中，最早发出的是 {_ids(view['first_preview'])}。")
    lines.extend(["按发出轮次列出，同轮并发不分先后。仅供复核，未执行任何查询。", ""])
    rows = {r["call"]: r for r in view["rows"]}
    for row in rows.values():
        title = f"第 {row['turn']} 轮 #{row['call']} {_NAMES[row['code']]}，第 {row['visible_from']} 轮可见。"
        lines.append(f"- **{_ACTIONS[row['action']]}**　{title}{_advice(row)}")
        if row["status"] == "unseen":
            if "ports" in row.get("targets", []):
                lines.append("  - 后续未核实到所列基础字段。端口按数字核对，协议和名称另查。")
            else:
                lines.append("  - 没有核实到后续目标证据。")
        if row.get("possible_sources"):
            lines.append("  - 多处遍历都可能触发该报错，不能确定首先出错的字段。")
    if view["reply_links"]:
        lines.extend(["", "### 后续回包", "", "一份回包只列一次，各自核对。不同快照的字段不能拼接。", ""])
    for link in view["reply_links"]:
        number = link["call"]
        lines.append(f"- #{number} 第 {link['turn']} 轮发出，第 {link['visible_from']} 轮可见。")
        for earlier in link["for_calls"]:
            row = rows[earlier]
            reply = next(r for r in row["followups"] if r["call"] == number)
            lines.append(f"  - 对照 #{earlier}，{_evidence(row, reply)}。")
    if view.get("container_links"):
        lines.extend(["", "### 跨工具核对容器", "", "按补查回包分别核对，不计入同工具重试或修正稿匹配。", ""])
        lines.extend("- " + container_evidence.describe(link) for link in view["container_links"])
    return "\n".join(lines) + "\n"
