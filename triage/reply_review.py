"""Private source diagnostics for structurally linked Holmes calls. No tool IDs or free text."""

from triage.log_pages import reviewed_events

REASONS = {
    "return_id": "回包里的调用编号与外层编号不符或缺失。",
    "return_tool": "回包里的工具名与请求不符或缺失。",
    "header": "回包开头的元数据不完整或有歧义。",
    "arguments": "请求参数无法还原。",
    "echo_parameters": "回包里的参数与请求不符。",
    "saved_parameters": "归档的参数与请求不符。",
    "status": "调用记录、可见回包或归档结果的状态、错误字段或返回码与预期结果冲突。",
    "visible_body": "无法将抽取的正文与这次回包一一对应。",
    "empty_page": "空结果缺少可核对的正文，或页脚的查询对象、时间范围、行数与请求或状态不符。",
    "multiple_containers": "空页汇总了多个容器，不能把它当作仅查询应用容器的结果。",
    "saved_body": "归档正文和可见回包不一致，需核对裁剪或转换过程。",
}
TITLE = "工具回包来源待核对"
ADVICE = "先比对原始请求、回包与工具归档。保留调用顺序，暂停依赖这条证据的限流归因或排除项修订。"


def inspect(raw, trace):
    # An unusable final diagnosis does not erase a verifiable call sequence.
    conflicts = {}
    events = reviewed_events(raw, trace, {}, conflicts=conflicts, allow_abstain=True)
    if not events or not conflicts:
        return None
    fields = ("call", "turn", "visible_from", "tool", "status")
    rows = [
        {**{key: event[key] for key in fields}, "reason": conflicts[event["call"]]}
        for event in events
        if event["call"] in conflicts
    ]
    rows.sort(key=lambda row: (row["visible_from"], row["call"]))
    return {"version": 1, "rows": rows}


def markdown(note):
    lines = ["## " + TITLE, ""]
    for row in note["rows"]:
        lines.append(
            f"- 调用 #{row['call']} 在第 {row['turn']} 轮发出，回包从第 {row['visible_from']} 轮可见。"
            + REASONS[row["reason"]]
        )
    return "\n".join([*lines, "", ADVICE, ""])
