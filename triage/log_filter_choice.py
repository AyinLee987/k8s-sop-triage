"""Explain empty results using counts from the same invocation, without planning a new query."""

from __future__ import annotations

from triage import log_filter_counts

_NOTES = {
    "source": "工具没有取得输入行，先核对日志来源和读取状态。",
    "window": "移除文本条件仍然为空。先核对容器时间、时区和窗口边界。",
    "clock": "只有缺少有效容器时刻的行能通过，先检查日志时间字段。",
    "include": "只移除包含条件就能留下行。请核对检索词与实际日志格式。",
    "exclude": "只移除排除条件就能留下行。请核对它会排除哪些证据。",
    "either": "两种单项对照都能留下行，但对应的行不同。先明确希望保留哪一类。",
    "both": "单独移除任何一项都没有可核对的行。核对两个条件的组合和查询意图。",
    "unknown": "有条件无法单独核对，保留不确定性。",
}


def _explain(data):
    options = data["options"]
    if options[0]["eligible"]:
        raise ValueError("expected empty page")
    full = options[-1]
    basis = "unbounded" if full["unbounded"] else "inside"
    visible = full[basis]
    result = {
        "total": data["total"],
        "inside": full["inside"],
        "bypassed": full["bypassed"],
        "unbounded": full["unbounded"],
        "outside": full["outside"],
    }
    if not data["total"]:
        return {**result, "check": "source"}
    if not visible:
        return {**result, "check": "clock" if full["bypassed"] else "window"}
    if any(o.get("method") == "withheld" for o in options):
        return {**result, "check": "unknown"}
    by_fields = {tuple(o["clear"]): o[basis] for o in options}
    first = by_fields.get(("filter",), 0)
    second = by_fields.get(("exclude_filter",), 0)
    # The original page is empty. No row passing the time check can survive
    # both single removals: otherwise it would already be visible.
    joint = visible - first - second
    if joint < 0:
        raise ValueError("overlapping empty-page groups")
    check = "either" if first and second else "include" if first else "exclude" if second else "both"
    return {**result, "check": check, "groups": {"include": first, "exclude": second, "joint": joint}}


def diagnose(logs, params, window_ms, result):
    """Only the fresh filter call supplies evidence. No later success, archive or grade is an input."""
    data = log_filter_counts.observe_empty(logs, params, window_ms, result)
    return _explain(data) if data is not None else None


def describe(info):
    if info is None:
        return ""
    parts = [_NOTES[info["check"]]]
    if info["unbounded"]:
        parts.append(f"没有设置时间限制，共 {info['unbounded']} 行输入。")
    elif info["total"]:
        parts.append(
            f"容器时刻在窗内 {info['inside']} 行，窗外 {info['outside']} 行，绕过时间判断 {info['bypassed']} 行。"
        )
    if groups := info.get("groups"):
        parts.append(
            f"按展示上限之前计，只因包含条件被过滤 {groups['include']} 行，只因排除条件被过滤 {groups['exclude']} 行，"
            f"同时不符合两项 {groups['joint']} 行。"
        )
    return "".join(parts)
