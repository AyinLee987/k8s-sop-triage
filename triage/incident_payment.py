"""Relate local payment follow-ups to the archive's exact call coordinates."""

from __future__ import annotations

from triage import (
    checkout_exclusions,
    decision_previews,
    dispatch_review,
    grading_feedback,
    holmes_io,
    query_review,
    series_coverage,
    tool_followup,
    trajectory,
)


def _log_binder(raw, messages, trace, turn):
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
            or event["visible_from"] > turn
            or ("turn" in ref and ref["turn"] != event["turn"])
            or params is None
            or not tool_followup._verified(raw, requests, replies, number, params)
        ):
            raise ValueError("unverified log reference")
        return {**ref, "call": number}

    return bind


def _window(raw, messages, trace, check):
    if not (bind := _log_binder(raw, messages, trace, check["turn"])):
        return None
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
            or not holmes_io.replay_counts_match(raw, trace["turns"])
        ):
            return None
        report = trajectory.parse_report(raw)
        if not report:
            return None
        series = len(list(series_coverage._lists(report))) == 1
        paid = checkout_exclusions._paid_endpoint(report)
        if not series and not paid:
            return None
        messages = holmes_io.history(raw)
        if not messages or messages[-1].get("content") != raw.get("result", raw.get("analysis")):
            return None
        note = decision_previews.inspect(messages, scope="answer", evidence=True)
        if not note or note["last"] != "answer" or note["turns"] != trace["turns"]:
            return None
        window = None
        if series and (check := note.get("payment_check")):
            try:
                window = _window(raw, messages, trace, check)
            except dispatch_review._INVALID:
                pass
        interval = note.get("interval_check") if series else None
        result = {"turn": trace["turns"], "window": window, "interval": interval}
        if paid and (question := note.get("checkout_check")) and question["turn"] == trace["turns"]:
            try:
                if bind := _log_binder(raw, messages, trace, question["turn"]):
                    result["checkout"] = {**question, "source": bind(question["source"])}
            except dispatch_review._INVALID:
                pass
        if window or interval or "checkout" in result:
            return result
    except dispatch_review._INVALID:
        return None
    return None


def _location(ref):
    return f"归档 #{ref['call']}（发出第 {ref['issued']} 个，返回第 {ref['returned']} 个，第 {ref['visible_from']} 轮可见）"


def _checkout_lines(check):
    source = check["source"]
    low, high = check["range_ms"]
    limit = "日志经过筛选。" if source["filtered"] else ""
    if source["omitted"]:
        limit += f"另有 {source['omitted']} 行未展示。"
    match = (
        "页内只有一种配法，最短和最长间隔按毫秒取整后符合该范围。"
        if source["possible"] == 1
        else f"{source['possible']} 种页内配法中有 {source['compatible']} 种与该范围相符。"
    )
    lines = [
        "## 哪些排除理由还缺下单计时",
        "",
        (
            f"第 {check['turn']} 轮的 `{check['field']}` 留下 {low}–{high} 毫秒未解释。"
            "按 v0.10.3 的调用顺序，PlaceOrder 到支付通过包含等待扣款的时间。成功调用也可能慢。"
        ),
        "",
    ]
    for item in check["questions"]:
        methods = "、".join(f"`{m}`" for m in item["methods"])
        lines.append(f"- 复核 `{item['field']}`（共 {item['objects']} 个对象）中涉及 {methods} 的排除依据。")
    lines.extend(
        [
            "",
            (
                f"下单日志来自第 {source['turn']} 轮发起的{_location(source)}。{limit}"
                f"按先后顺序可配 {source['pairs']} 组。{match}时间相符不能确认同一订单。"
            ),
            "",
            "先按订单核实发起扣款的时刻与每次调用的起止。缺失的计时不能当成零，也不能仅凭总时长新增根因。",
            "",
        ]
    )
    return lines


def markdown(note):
    if not note:
        return ""
    lines = _checkout_lines(note["checkout"]) if "checkout" in note else []
    if note["window"] or note["interval"]:
        lines.extend(["## 支付前的证据还缺什么", ""])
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
