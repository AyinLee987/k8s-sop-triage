"""Optional V4 assertions about failures visible on frontend business log pages."""

from __future__ import annotations

import re

from triage import visible_claims, visible_failures
from triage.trajectory import observation_events, parse_report

MODE = "visible-none-v1"
INSTRUCTION = (
    "前端日志复核实验。仅当 not_causes 的对象是 frontend，且排除依据确实包含以下一项观察时，"
    "在 why 正文之后加一个空格，再追加一个对应的独立标记，放在末尾。范围只限本次工具已展示的该对象前端业务请求日志。"
    "没有看到状态码为 500 的完成记录用 [[log:none:http_500:all_visible]]，"
    "没有看到任何 5xx 完成记录用 [[log:none:http_5xx:all_visible]]，"
    "没有看到同页内同一请求同时出现 error 级 request error 和 5xx 完成记录用 [[log:none:paired_errors:all_visible]]。"
    "只能写一个。没有可用日志、只核对了部分页面、只讨论某个时段或原因、没作以上判断时不写。"
    "不能因未看到反例就认定服务健康，不要为使用标记新增排除项。"
)


_METRICS = {
    "http_500": "未见 HTTP 500 完成记录",
    "http_5xx": "未见 HTTP 5xx 完成记录",
    "paired_errors": "未见同页同请求配对的错误行和 5xx 完成记录",
}
_SUFFIX = re.compile(r"\[\[log:none:(http_500|http_5xx|paired_errors):all_visible\]\]\Z")
_REASONS = {
    "wrong_mode": "模式或提示版本不匹配",
    "invalid_report": "最终报告或调用轨迹不完整",
    "no_declaration": "没有声明可核对的观察",
    "bad_form": "标记有歧义或不在排除依据末尾",
    "bad_target": "无法将标记定位至单一前端对象",
    "no_pages": "没有该对象可核实的业务完成记录",
    "missing_pages": "部分成功查询无法核实",
}


def looks_marked(text):
    return isinstance(text, str) and ("[[" in text or "]]" in text or "log:none:" in text.lower())


def _marker(why):
    if not isinstance(why, str):
        return None
    match = _SUFFIX.search(why.rstrip())
    if not match or not match.start() or not why[match.start() - 1].isspace():
        return None
    prefix = why[: match.start()].strip()
    if not prefix or looks_marked(prefix):
        return None
    return match[1]


def _scope(events, args, pod):
    return {
        event["call"]
        for event in events
        if event.get("tool") == "fetch_pod_logs"
        and event.get("service") == "frontend"
        and event.get("boutique")
        and event.get("status") == "success"
        and event.get("visible_from")
        and (not pod or args.get(event["call"], {}).get("pod_name") == pod)
    }


def _verify(measure, pages, calls):
    selected = [p for p in pages if p["call"] in calls]
    base = {"measure": measure, "checked_pages": len(selected), "requested_pages": len(calls)}
    for row in selected:
        count = row["http_500"] + row["other_5xx"] if measure == "http_5xx" else row[measure]
        if count:
            return {
                **base,
                "state": "refuted",
                "call": row["call"],
                "visible_from": row["visible_from"],
                "count": count,
            }
    if not selected or len(selected) < len(calls):
        return {**base, "state": "unverifiable", "reason": "missing_pages" if selected else "no_pages"}
    return {**base, "state": "no_counterexample"}


def inspect(record, trace):
    """Evaluate only the declared predicate. Text around it never acquires an automatic edit."""
    if "log_assertion_mode" not in record:
        return None
    result = {"version": 1, "items": []}
    if record["log_assertion_mode"] != MODE or record.get("prompt_version") != "v4":
        return {**result, "reason": "wrong_mode"}
    report = parse_report(record)
    if not report or trace.get("state") not in ("review", "no_flags"):
        return {**result, "reason": "invalid_report"}
    args = {}
    events = observation_events(record, log_args=args)
    if events is None or [e["call"] for e in events] != [e["call"] for e in trace["events"]]:
        return {**result, "reason": "invalid_report"}
    pages = None
    for i, item in enumerate(report.get("not_causes", [])):
        target = visible_claims.frontend_target(item.get("object"))
        why = item.get("why")
        if not target and not looks_marked(why):
            continue
        base = {"claim": f"not_causes.{i}"}
        if not looks_marked(why):
            verdict = {"state": "missing", "reason": "no_declaration"}
        elif not target:
            verdict = {"state": "unverifiable", "reason": "bad_target"}
        elif not (measure := _marker(why)):
            verdict = {"state": "unverifiable", "reason": "bad_form"}
        else:
            if pages is None:
                pages = visible_failures.page_facts(record, trace)
            verdict = _verify(measure, pages, _scope(events, args, target["pod"]))
        result["items"].append({**base, **verdict})
    if not result["items"]:
        result["reason"] = "no_declaration"
    return result


def markdown(view):
    if not view:
        return ""
    lines = ["## 前端日志断言核对", ""]
    if view.get("reason"):
        lines.append(_REASONS[view["reason"]] + "。")
    for row in view["items"]:
        label = f"`{row['claim']}.why`"
        if "measure" in row:
            label += " · " + _METRICS[row["measure"]]
        if row["state"] == "refuted":
            detail = (
                f"调用 #{row['call']} 从第 {row['visible_from']} 轮起可见。"
                f"{visible_claims.statement(row)}，与该标记矛盾。"
            )
        elif row["state"] == "no_counterexample":
            detail = f"在 {row['checked_pages']} 页可核实的请求中没找到反例。"
        else:
            detail = _REASONS[row["reason"]] + "。"
        lines.append(f"- {label}。{detail}")
    lines.extend(["", "只核对标记的含义。未见反例不证明日志完整、断言正确或服务健康，不能据此改变根因判断。"])
    return "\n".join(lines) + "\n"
