"""Render time-error follow-up evidence from the same reader as the live observer."""

from __future__ import annotations

from triage.drift_log_followup import trace

__all__ = ["describe", "trace"]


def describe(page):
    bounds = page["after"]
    if bounds["start_time"] == "absolute":
        window = "指定了绝对起止时间" if bounds["end_time"] == "absolute" else "指定了绝对起点，未指定终点"
    elif bounds["start_time"] == "relative":
        window = "采用相对起点"
    else:
        window = "未指定起止时间"
    fields = {
        "start_time": "起点",
        "end_time": "终点",
        "limit": "展示上限",
        "filter": "包含条件",
        "exclude_filter": "排除条件",
    }
    changed = "、".join(label for k, label in fields.items() if k in page["changed"])
    when = "首次看到非空页" if page["first_rows"] else "首次看到通过原文字条件的行"
    text = (
        f"第 {page['visible_from']} 轮在同名 Pod 后查 #{page['issued']} {when}，"
        f"展示 {page['shown']:,}/{page['available']:,} 行。后查{window}，{changed}有变化。"
    )
    if page["test"] == "no_condition":
        text += "原请求没有文字条件。"
    elif page["test"] == "unverified":
        text += "未能核对原文字条件。"
    elif page["predicate"] == "exclude_only":
        text += f"按原排除条件，展示行中可保留 {page['hits']:,} 行。"
    else:
        text += f"展示行中有 {page['hits']:,} 行符合原文字条件。"
    return text + "原时间窗无效，不能确认时间覆盖。"
