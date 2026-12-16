"""Review verified table replies with literal nulls. Never evaluate a recorded pattern."""

from __future__ import annotations

from triage import holmes_io, query_review, tool_followup, tool_localization, trajectory

_FIELDS = ("field_selector", "label_selector", "filter_pattern")
_POSITION = ("call", "turn", "visible_from")


def _position(row):
    return {key: row[key] for key in _POSITION}


def _comparisons(row, params, later):
    """Keep changes of projection explicit. Clearing a selector can expose different objects."""
    matches = []
    required = "field_selector" if row["category"] == "selector" else "filter_pattern"
    for other, query, data in later:
        if other["turn"] < row["visible_from"] or other["category"] != "nonempty":
            continue
        if query["kind"] != params["kind"] or query["namespace"] != params["namespace"]:
            continue
        changed = [k for k in _FIELDS if (params[k] or "") != (query[k] or "")]
        if required not in changed or any(params[k] != "null" or query[k] for k in changed):
            continue
        same = params["columns"] == query["columns"]
        lines = data["rows"]
        if query["filter_pattern"] == "null" and any("null" not in line for line in lines):
            continue
        count = None
        if same and "filter_pattern" in changed and all(line.splitlines() == [line] for line in lines):
            # Only the fixed literal, on the visible rows of this one later reply.
            count = sum("null" in line for line in lines)
        matches.append(
            {
                **_position(other),
                "count": other["count"],
                "cleared": changed,
                "same_columns": same,
                "matching_rows": count,
            }
        )
    return sorted(matches, key=lambda r: (r["visible_from"], r["turn"], r["call"]))


def _check(raw):
    trace = trajectory.review(raw)
    if tool_localization.locate(raw)["state"] != "ready":
        return None
    replies = {m["tool_call_id"]: m for m in holmes_io.evidence_history(raw) if m["role"] == "tool"}
    tables = []
    for row, pair in query_review._linked_queries(raw, trace):
        if row["kind"] != "table" or not pair:
            continue
        params, body = pair
        if params["namespace"] != "boutique" or body["notes"] != []:
            continue
        if tool_followup._verified(raw, replies, row["call"], params):
            tables.append((row, params, body))
    rows = []
    for row, params, data in tables:
        literal = [key for key in _FIELDS if params[key] == "null"]
        if row["category"] == "selector" and "field_selector" in literal and data["header"] is None:
            category = "selector"
        elif row["category"] == "empty" and "filter_pattern" in literal and "field_selector" not in literal:
            category = "empty"
        else:
            continue
        rows.append(
            {
                **_position(row),
                "category": category,
                "literal": literal,
                "comparisons": _comparisons(row, params, tables),
            }
        )
    if rows:
        return {"version": 1, "rows": sorted(rows, key=lambda r: (r["turn"], r["call"]))}
    return None


def inspect(raw):
    try:
        return _check(raw)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError, RecursionError):
        return None


def markdown(view):
    lines = ["## 表格参数中的字符串 null", ""]
    for row in view["rows"]:
        lines.append(
            f"- 第 {row['turn']} 轮 #{row['call']} 发出，第 {row['visible_from']} 轮可见。"
            f"{'、'.join(row['literal'])} 使用了字符串 null。"
        )
        if row["category"] == "selector":
            lines.append("  - 选择器报错。先确认需要按哪个字段和取值筛选。只在确认无需字段限制后移除这一项。")
        else:
            lines.append("  - 表格为空，没有选择器报错。不能判断过滤前有几行。")
        if "label_selector" in row["literal"]:
            lines.append("  - 标签条件会选择带 null 键的对象，移除它会改变查询范围。")
        if "filter_pattern" in row["literal"]:
            lines.append("  - 文本条件只保留含小写 null 的行。先确认是否需要匹配这段文字。")
        for later in row["comparisons"]:
            note = (
                f"  - #{later['call']} 第 {later['turn']} 轮发出，第 {later['visible_from']} 轮可见。"
                f"清空了 {'、'.join(later['cleared'])}，返回 {later['count']} 行。"
            )
            if not later["same_columns"]:
                note += "展示列也改变了，无法按原列对照。"
            elif later["matching_rows"] is not None:
                note += f"展示列相同。这次可见的行中有 {later['matching_rows']} 行含小写 null。"
            lines.append(note)
    lines.extend(["", "仅核对已展示的行。后续返回无法还原早先的资源列表，不能据此判定服务有无故障。"])
    return "\n".join(lines) + "\n"
