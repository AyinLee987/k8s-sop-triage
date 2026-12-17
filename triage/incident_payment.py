"""Relate local payment follow-ups to the archive's exact call coordinates."""

from __future__ import annotations

from triage import (
    decision_previews,
    dispatch_review,
    grading_feedback,
    holmes_io,
    query_review,
    series_coverage,
    tool_followup,
    trajectory,
)


def _window(raw, messages, trace, check):
    """Three different orders: request, reply and archived tool. Join by ID."""
    requests, replies = holmes_io.completed_tools(messages)
    sent, returned = list(requests), list(replies)
    archive = {tool["tool_call_id"]: i for i, tool in enumerate(raw["tool_calls"], 1)}
    conflicts = {}
    events = trajectory.observation_events(raw, conflicts=conflicts)
    # The report reviewer adds retrospective follow_up pointers to failed
    # queries. They are not observations and cannot affect the ID join.
    observed = [{k: v for k, v in row.items() if k != "follow_up"} for row in trace["events"]]
    if (
        not events
        or not holmes_io._same_json(events, observed)
        or not len(archive) == len(events) == len(sent) == len(replies)
    ):
        return None

    def bind(ref):
        key = sent[ref["issued"] - 1]
        number = archive[key]
        event = events[number - 1]
        params = query_review._object(requests[key]["function"]["arguments"])
        if (
            key != returned[ref["returned"] - 1]
            or number in conflicts
            or event["tool"] != "fetch_pod_logs"
            or event["status"] != "success"
            or event["visible_from"] != ref["visible_from"]
            or event["visible_from"] > check["turn"]
            or params is None
            or not tool_followup._verified(raw, requests, replies, number, params)
        ):
            raise ValueError("unverified log reference")
        return {"call": number, **ref}

    return {
        "basis": check["basis"],
        "seconds": check["seconds"],
        "limit": check["limit"],
        "checkout_omitted": check["checkout_omitted"],
        "template": bind(check["template"]),
        "anchor": bind(check["anchor"]),
        "payments": [bind(r) for r in check["payments"]],
    }


def inspect(raw, trace):
    """Only an intact final answer can contribute evidence. No replayed tool requests."""
    try:
        if (
            trace["state"] not in ("review", "no_flags")
            or raw.get("record_only")
            or grading_feedback.FIELDS.intersection(raw)
            or any(
                key in raw and (type(raw[key]) is not int or raw[key] != expected)
                for key, expected in (("num_compactions", 0), ("num_llm_calls", trace["turns"]))
            )
        ):
            return None
        report = trajectory.parse_report(raw)
        if not report or len(list(series_coverage._lists(report))) != 1:
            return None
        messages = holmes_io.history(raw)
        if not messages or messages[-1].get("content") != raw.get("result", raw.get("analysis")):
            return None
        note = decision_previews.inspect(messages, scope="answer", evidence=True)
        if not note or note["last"] != "answer" or note["turns"] != trace["turns"]:
            return None
        window = None
        if check := note.get("payment_check"):
            try:
                window = _window(raw, messages, trace, check)
            except dispatch_review._INVALID:
                pass
        interval = note.get("interval_check")
        if window or interval:
            return {"turn": trace["turns"], "window": window, "interval": interval}
    except dispatch_review._INVALID:
        return None
    return None


def _location(ref):
    return f"归档 #{ref['call']}（发出第 {ref['issued']} 个，返回第 {ref['returned']} 个，第 {ref['visible_from']} 轮可见）"


def markdown(note):
    if not note:
        return ""
    lines = ["## 支付前的证据还缺什么", ""]
    if window := note["window"]:
        lines.extend([f"按 UTC 解读 `{window['basis']}` 的时段，已核实的支付查询都在该时段开始前结束。", ""])
        for page in window["payments"]:
            delta = page["before_ns"]
            seconds = f"{delta // 10**9}.{delta % 10**9:09d}".rstrip("0").rstrip(".")
            lines.append(f"- {_location(page)}，提前 {seconds} 秒结束。")
        lines.extend(
            [
                "",
                (
                    f"先确认时区、Pod 身份和日志可用性。建议核对支付查询归档 #{window['template']['call']} 的目标，"
                    f"保留 {window['limit']} 行上限，把时间换成下单查询{_location(window['anchor'])}的 {window['seconds']} 秒窗口。"
                    f"这页下单结果有 {window['checkout_omitted']} 行未展示。尚未补查。"
                ),
                "",
            ]
        )
    if interval := note["interval"]:
        lines.extend(
            [
                (
                    f"`{interval['field']}` 写为网络原因。`{interval['basis']}` 列出的 {interval['count']} 个间隔"
                    f"中位数为 {interval['median_ms']} 毫秒，单凭总间隔无法区分返回耗时、下单进程内等待和支付发起后的耗时。"
                ),
                "",
                "请核对同一笔订单收到上一次下游响应和发起支付的时刻，确认两端计时位置及独立的网络证据。跨服务时钟和订单配对也需验证。",
                "",
            ]
        )
    return "\n".join(lines)
