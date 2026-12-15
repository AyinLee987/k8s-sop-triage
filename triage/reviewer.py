"""A constrained, offline second opinion. Only a proposal, never a repair command."""

from __future__ import annotations

import copy
import hashlib
import json

from triage.trajectory import object_services, parse_report, review

GUIDE = {
    "invalid_log_arguments": ("日志调用参数无法解析为唯一的 JSON 对象", "检查该轮请求格式，不能把参数错误当作日志为空"),
    "literal_log_parameter": (
        "日志查询使用字符串 null，缺少仅改这一项的成功对照",
        "核对该值是否本就要匹配文本，勿据此排除服务",
    ),
    "log_parameter_retry": (
        "仅将字符串 null 改为 JSON 空值后，后续查询返回数据",
        "核对查询意图与实际时间区间，单次对照不能证明诊断因果",
    ),
    "incomplete_trace": ("工具请求、返回或轮次缺失", "补齐轨迹并按调用 ID 核对"),
    "nonfinal_report": ("结构化结论后还有正文", "人工核对后文是否补充、修改或撤回这份结论"),
    "malformed_report": ("最终报告结构不完整", "核实最后一份 JSON，保留原文"),
    "run_error": ("原诊断执行失败", "先排查执行错误"),
    "pod_container_scope": (
        "Pod 汇总值无法定位到边车，也不能证明拖慢业务",
        "核对同窗口各容器的限流计数和阻塞业务请求的证据",
    ),
    "visible_log_conflict": (
        "报告与已展示的前端日志矛盾",
        "核对同一请求的前端记录和状态码，再检查时间范围。这条证据不能单独判定服务根因。",
    ),
    "empty_logs_exclusion": (
        "日志查询缺失有效返回，无法凭此排除服务",
        "核对日志覆盖、请求路径以及同一 RPC 的客户端和服务端耗时",
    ),
    "refusal_baseline": ("拒卡可能是既有校验行为", "对照健康期拒卡率、卡种和受影响的请求"),
    "transient_scope": ("报告提到发布期间的短暂异常", "核对失败请求的时间与主诉，集中结束不能证明是发布导致"),
    "latency_boundary": ("应用与网络延迟可能混淆", "对齐同一 RPC 的两端计时、连接等待和重传"),
    "confidence_scope": ("结论把握高，机制仍未定", "核对高把握所指的是服务位置还是证据局限。保留报告明示的机制未定"),
    "mechanism_overlap": ("不同机制能解释同一观测", "原报告给出高把握，但也列出无法区分的另一类机制。请指出区分两者的实际观测，或把定位与机制推断分开写"),
    "mechanism_detail": ("同一机制内的细节未定", "原报告将备选解释归入相同类别。核查具体端点或子类型的证据，避免因细节未定而否定整个机制"),
    "confidence_conflict": ("高置信结论仍包含未区分的替代解释", "确认未定项涉及对象、机制还是具体端点"),
}


def digest(obj):
    token = json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    return hashlib.sha256(token).hexdigest()


def packet(screen, ticket):
    """Use an independent opaque ticket per run. No paths or raw model/tool strings."""
    body = {"ticket": ticket, "trace": screen}
    return {**body, "digest": digest(body)}


def propose(task):
    """Deterministic baseline. Require positive sign of overclaiming before proposing a change."""
    trace = task["trace"]
    edits = []
    if trace["state"] == "review":
        claims = {c["id"]: c for c in trace["claims"]}
        for i, finding in enumerate(trace["findings"]):
            if finding["action"] != "qualify":
                continue
            tags = claims[finding["claim"]].get("tags", [])
            code = finding["code"]
            if (
                code == "pod_container_scope"
                and "explicit_sidecar_cause" in tags
                and "aggregate_acknowledged" in tags
                and "not_distinguishable" in tags
                and finding["calls"]
            ):
                edits.append({"finding": i, "decision": "qualify", "calls": finding["calls"]})
    return {"digest": task["digest"], "edits": edits}


def validate(task, reply):
    """Do not allow the reviewer to author new claims or to cite unrelated tool calls."""
    if not isinstance(reply, dict) or set(reply) != {"digest", "edits"} or reply["digest"] != task["digest"]:
        raise ValueError("response is not bound to this review packet")
    trace = task["trace"]
    edits = reply["edits"]
    if not isinstance(edits, list) or (edits and trace["state"] != "review"):
        raise ValueError("trace does not support edits")
    seen = set()
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"finding", "decision", "calls"}:
            raise ValueError("invalid edit fields")
        idx = edit["finding"]
        if type(idx) is not int or not 0 <= idx < len(trace["findings"]) or idx in seen:
            raise ValueError("unknown or duplicate finding")
        seen.add(idx)
        finding = trace["findings"][idx]
        if edit["decision"] not in ("qualify", "reopen") or edit["decision"] != finding["action"]:
            raise ValueError("decision outside allowed scope")
        if (
            not isinstance(edit["calls"], list)
            or not edit["calls"]
            or any(type(i) is not int for i in edit["calls"])
            or edit["calls"] != finding["calls"]
        ):
            raise ValueError("expected exact evidence references")


def candidate(record, task, reply):
    """Reconstruct locally. The original stays untouched. Keep unaffected members of a grouped exclusion."""
    if task != packet(review(record), task["ticket"]):
        raise ValueError("trace has changed")
    validate(task, reply)
    answer = copy.deepcopy(parse_report(record))
    changes = []
    reopened = {}
    for edit in reply["edits"]:
        f = task["trace"]["findings"][edit["finding"]]
        section, index = f["claim"].split(".")
        item = answer[section][int(index)]
        reason, check = GUIDE[f["code"]]
        changes.append(
            {
                "claim": f["claim"],
                "service": f["service"],
                "calls": f["calls"],
                "decision": edit["decision"],
                "reason": reason,
                "next_check": check,
            }
        )
        if edit["decision"] == "qualify":
            # Preserve the location as a hypothesis, never silently carry over numerical causal claims.
            answer[section][int(index)] = {
                "object": item["object"],
                "role": item.get("role"),
                "mechanism": "unknown",
                "confidence": "low",
                "cause": f"待核实。{reason}",
                "evidence_calls": f["calls"],
                "observed_pod_limits": [
                    m
                    for e in task["trace"]["events"]
                    if e["call"] in f["calls"]
                    for m in e.get("pod_cpu", [])
                    if m["service"] == f["service"]
                ],
                "next_check": check,
            }
        else:
            reopened.setdefault(int(index), set()).add(f["service"])
    if changes:
        exclusions = []
        for idx, item in enumerate(answer.get("not_causes", [])):
            if idx in reopened:
                remaining = [name for name in object_services(item["object"]) if name not in reopened[idx]]
                if not remaining:
                    continue
                # Do not repeat the original grouped justification about a reopened service.
                item = {
                    "object": ", ".join(remaining),
                    "why": f"沿用原报告 not_causes.{idx} 对其余服务的判断。",
                }
            exclusions.append(item)
        answer["not_causes"] = exclusions
        answer["explanation"] = "部分判断需要补证，见 changes。其他条目沿用原报告。"
        answer.setdefault("unexplained", []).extend(f"{c['service']} 待核实。{c['reason']}" for c in changes)
    return {
        "packet_digest": task["digest"],
        "original_unchanged": True,
        "state": "proposed" if changes else "unchanged",
        "changes": changes,
        "suggested_answer": answer if changes else None,
    }


def markdown(trace):
    lines = [
        "# 排障证据复核",
        "",
        "以下为核查建议。调用编号从 1 开始，同轮请求不能使用同轮结果。",
        "",
        f"状态 {trace['state']}，共 {len(trace['events'])} 次工具调用。",
        "",
    ]
    for f in trace["findings"]:
        title, check = GUIDE[f["code"]]
        refs = "、".join(f"#{i}（第 {trace['events'][i - 1]['turn']} 轮）" for i in f["calls"])
        if f["code"] in {"invalid_log_arguments", "literal_log_parameter", "log_parameter_retry"}:
            events = [trace["events"][i - 1] for i in f["calls"]]
            e = next((x for x in events if x.get("retry_call")), events[0])
            fields = "、".join(e.get("literal_null", [])) or "arguments"
            extra = f"第 {e['turn']} 轮调用 #{e['call']} 的 {fields}，最早第 {e['visible_from']} 轮能看到返回。"
            if e.get("before_zero_match"):
                extra += f" 过滤前有 {e['before_zero_match']} 条，包含条件匹配到 0 条。"
            if e.get("retry_call"):
                control = trace["events"][e["retry_call"] - 1]
                extra += (f" 第 {control['turn']} 轮调用 #{control['call']} 作对照，"
                          f"第 {e['retry_visible_from']} 轮起可见。")
                extra += " 起止时间固定。" if e["fixed_range"] else " 时间范围可能随调用移动。"
            lines.extend([f"## {f['service'] or '日志查询'} · {title}", "", extra, "", check + "。", ""])
            continue
        lines.extend(
            [
                f"## {f['service'] or '本次运行'} · {title}",
                "",
                f"关联判断 {f['claim'] or '整条记录'}，可核对的调用 {refs or '缺失'}。",
                "",
                check + "。",
                "",
            ]
        )
    if not trace["findings"]:
        lines.append("没有触发规则，诊断正确性仍需独立验证。")
    return "\n".join(lines) + "\n"
