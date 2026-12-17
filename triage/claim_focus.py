"""Read-only review of one statement about a failure alongside a latency complaint."""

from __future__ import annotations

import re
from unicodedata import normalize

from triage import (
    cart_rpc_review,
    claim_subject,
    latency_context,
    latency_edit,
    trajectory,
)

# This restricts which *reported names* we can display in context. It is
# neither a call graph nor evidence that a given service handled a request.
_NAMES = {
    ("GET", "/cart"): {
        "frontend",
        "cartservice",
        "productcatalogservice",
        "currencyservice",
        "shippingservice",
    },
    ("POST", "/cart/checkout"): {"frontend", "checkoutservice", "paymentservice"},
}
_BREAK = re.compile(r"[；。！？;\n]")
_WITHDRAW = re.compile(r"撤销|忽略|取消|无效|推翻|否定|收回|修正|失效")


def _texts(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield key
            yield from _texts(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _texts(value)
    elif isinstance(obj, str):
        yield obj


def _conflict(report, index, service):
    if not trajectory._standalone(report, {"root_causes", "not_causes", "explanation", "unexplained"}):
        return True
    fields = {"object", "cause", "mechanism", "role", "confidence", "evidence", "alternatives", "explains"}
    if any(not trajectory._standalone(r, fields) for r in report["root_causes"]):
        return True
    context = [report.get("explanation", ""), *report.get("unexplained", [])]
    if not all(isinstance(s, str) for s in context):
        return True
    others = [r for i, r in enumerate(report["root_causes"]) if i != index]
    if any(service in trajectory.services(r["object"]) for r in others):
        return True
    # A second attribution, qualification or retraction takes precedence.
    # The top-level explanation can also refer back without naming the service.
    for top, values in ((True, context), (False, others)):
        for text in _texts(values):
            if any(not ch.isprintable() and not ch.isspace() for ch in text):
                return True
            for part in _BREAK.split(normalize("NFKC", text)):
                named = service in trajectory.services(part)
                compact = "".join(part.split())
                if (top or named) and (latency_context._CONFLICT.search(compact) or _WITHDRAW.search(compact)):
                    return True
                if named and latency_context._EFFECT.search(compact):
                    return True
    return False


def _subject(raw, report, timing, calls):
    arguments, conflicts = {}, {}
    events = trajectory.observation_events(raw, log_args=arguments, conflicts=conflicts)
    if not events or any(
        call in conflicts
        or call not in arguments
        or not isinstance(raw["tool_calls"][call - 1]["result"].get("data"), str)
        for call in calls
    ):
        return None
    pods = {
        args["pod_name"]
        for n, args in arguments.items()
        if n not in conflicts and args.get("namespace") == "boutique" and isinstance(args.get("pod_name"), str)
    }
    index = int(timing["claim"].split(".")[1])
    obj = report["root_causes"][index]["object"]
    names = trajectory.services(obj)
    if (
        len(names) == 1
        and names[0] in _NAMES.get((timing["method"], timing["path"]), ())
        and claim_subject.resolution(obj, pods) != "unresolved"
        and not _conflict(report, index, names[0])
    ):
        return names[0]
    return None


def project(raw):
    """Use the original record alone. Preserve all roots even when the view is available."""
    result = {"version": 1, "state": "abstain", "roots": []}
    if not isinstance(raw, dict):
        return result
    trace = trajectory.review(raw)
    if trace["state"] not in ("review", "no_flags") or not (report := trajectory.parse_report(raw)):
        return result
    roots = [
        {"claim": item["id"], "role": item["role"], "services": item["services"]}
        for item in trace["claims"]
        if item["id"].startswith("root_causes.")
    ]
    result.update(state="unchanged", roots=roots)
    if (
        not any(r["role"] == "secondary" for r in roots)
        or raw.get("route_counts") is not None
        or not (assessment := latency_edit.assess(raw, trace, report))
    ):
        return result
    edit, stats, timing = assessment
    if not (service := _subject(raw, report, timing, edit["calls"])):
        return result
    bad, good = timing["failed"], timing["checkout"]
    failure = {
        "field": edit["field"],
        "claim": timing["claim"],
        "reported_service": service,
        "report_turn": trace["turns"],
        "calls": edit["calls"],
        "sample": edit["basis"],
        "support_visible_from": timing["visible_from"],
        **{k: timing[k] for k in ("method", "path", "kind")},
        **{k: bad[k] for k in ("call", "visible_from", "count", "min_ms", "max_ms")},
        "related_exclusions": [
            c["id"] for c in trace["claims"] if c["id"].startswith("not_causes.") and service in c["services"]
        ],
    }
    if timing["path"] == "/cart":
        # Page counts are independent. A burst can be a subset of the page.
        rpc = cart_rpc_review.inspect(raw, trace)
        for page in (rpc or {}).get("pages", []):
            if page["call"] == bad["call"]:
                failure["page_counts"] = {
                    status: sum(g["count"] for g in page["groups"] if g["state"] == status)
                    for status in ("caller", "unpaired", "unrecognized")
                }
        if groups := cart_rpc_review._burst_groups(raw, trace, timing):
            failure["burst_groups"] = groups
    result.update(
        state="separated",
        complaint={
            k: stats[k]
            for k in (
                "requests",
                "slow",
                "http_5xx",
                "orders",
                "failed",
                "slow_checkout_not_failed_min",
                "slow_without_http_5xx_min",
                "slow_outside_checkout_min",
            )
        },
        checkout_200={
            **{key: good[key] for key in ("count", "min_ms", "max_ms")},
            "not_matched_min": max(0, good["count"] - (stats["orders"] - stats["failed"])),
        },
        failure=failure,
    )
    return result


def _span(group):
    low, high = group["min_ms"], group["max_ms"]
    return f"{low} 毫秒" if low == high else f"{low} 至 {high} 毫秒"


def markdown(view):
    if not view or view["state"] != "separated":
        return ""
    stats, bad, ok = view["complaint"], view["failure"], view["checkout_200"]
    calls = "、".join(f"#{n}" for n in bad["calls"])
    without = stats["slow_without_http_5xx_min"]
    share = "均未返回 5xx" if without == stats["slow"] else f"其中至少 {without} 个没有返回 5xx"
    lines = [
        "## 哪些慢请求还需要解释",
        "",
        (
            f"监控摘要记录 {stats['requests']} 个请求，慢请求 {stats['slow']} 个，"
            f"{share}。"
            f"下单 {stats['orders']} 笔，失败 {stats['failed']} 笔。"
            f"**至少 {stats['slow_checkout_not_failed_min']} 笔下单慢且未计为失败。**"
        ),
    ]
    if stats["slow_outside_checkout_min"]:
        lines.append(f"下单以外还有至少 {stats['slow_outside_checkout_min']} 个慢请求。以上下界不能直接相加。")
    lines += [
        "",
        (
            f"单独复核第 {bad['report_turn']} 轮报告的 `{bad['field']}`。"
            f"调用 #{bad['call']} 从第 {bad['visible_from']} 轮可见，"
            f"{bad['count']} 笔 `{bad['method']} {bad['path']}` 返回 500，耗时 {_span(bad)}。"
        ),
    ]
    if bad["sample"] == "conditional_card":
        lines.append("同一请求有拒卡错误，是否对应摘要里唯一的失败下单仍需逐笔核对。")
    else:
        lines.append("监控摘要计入的 5xx 为零。这些 500 未直接计入该统计，是否发生在窗口外仍未确定。")
        if groups := bad.get("burst_groups"):
            lines += ["", f"仅核对报告所指的 {bad['count']} 笔失败，按同一页的请求编号配对。"]
            lines.extend("- " + cart_rpc_review.description(group) for group in groups)
            lines += [
                "",
                "这些记录最多能定位前端在哪次调用收到错误。要确认实际故障服务，还需核对路由和服务端入口。",
            ]
        elif bad["method"] == "GET":
            lines.append("无法逐笔核对这批失败的调用。不能用整页的其他报错补证。")
        if p := bad.get("page_counts"):
            parts = [
                f"{p[key]} 笔{label}"
                for key, label in (
                    ("caller", "能定位调用"),
                    ("unrecognized", "配对后未识别调用"),
                    ("unpaired", "未配到错误行"),
                )
                if p[key]
            ]
            lines.append(
                "本页可核对的全部购物车读取 500 中，" + "，".join(parts) + "。整页统计不能替代逐笔核对。"
            )
    lines += [
        "",
        (
            f"核对调用 {calls}，所用回包到第 {bad['support_visible_from']} 轮可见。"
            f"同一 Pod 名下，另见 {ok['count']} 笔下单返回 200，耗时 {_span(ok)}。"
        ),
    ]
    if ok["not_matched_min"]:
        lines.append(f"即使尽可能配对，至少 {ok['not_matched_min']} 笔无法与摘要中未计为失败的下单一一对应。")
    lines += [
        (
            "先核对采集范围，再按同一笔慢下单比较各服务调用耗时，检查是否有共享依赖或排队。"
            "这些计数无法确定延迟贡献是否为零。"
        ),
        "",
        "原报告的根因索引保留如下。角色和服务名来自原报告，归因待核。",
        "",
    ]
    for item in view["roots"]:
        role = {"primary": "主要", "secondary": "次要"}.get(item["role"], "未标明")
        services = "、".join(item["services"]) or "服务名未识别"
        lines.append(f"- `{item['claim']}`　{role}　{services}")
    if bad["related_exclusions"]:
        refs = "、".join(f"`{key}`" for key in bad["related_exclusions"])
        lines += [
            "",
            f"排除项 {refs} 也提到 {bad['reported_service']}。请核对所指容器和机制是否相同，再判断有无矛盾。",
        ]
    return "\n".join(lines) + "\n"
