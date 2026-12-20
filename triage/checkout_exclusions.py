"""Review one checkout time range beside a log-based exclusion.

PlaceOrder to the checkout process's 'payment went through' includes waiting
for Charge. This check never treats a paid marker as entry into the payment
service, asserts that two events have the same identity or edits an exclusion.
"""

from __future__ import annotations

import re
from itertools import pairwise

from triage import (
    cart_claim,
    checkout_markers,
    checkout_pairing,
    dispatch_review,
    log_control,
    log_stages,
    query_review,
    series_followup,
    tool_coach,
    trajectory,
)
from triage.log_time import NS, timestamp_ns

_CO = "checkoutservice"
_METHODS = {
    "cartservice": "GetCart",
    "productcatalogservice": "GetProduct",
    "currencyservice": "Convert",
    "shippingservice": "GetQuote",
    "paymentservice": "Charge",
}
_MS = 1_000_000
_EDGE = re.compile(trajectory._PAYMENT_EDGE, re.IGNORECASE | re.ASCII)
_RANGE = re.compile(
    r"(?<![\d.+−-])([1-9][0-9]{0,5})\s*[-–~至]\s*([1-9][0-9]{0,5})\s*(?:ms\b|毫秒)",
    re.IGNORECASE | re.ASCII,
)
# The legacy payment shorthand can also mean the *start* of payment.
# Only extend a review to Charge on a literal success marker immediately
# followed by the duration. Don't borrow an endpoint from another clause.
_THROUGH_CHARGE = re.compile(
    r"checkoutservice\s*[:：]?\s*(?:内部\s*)?(?:prepare\s*阶段\s*)?[(（]?\s*"
    r"(?:PlaceOrder|\[PlaceOrder\])\s*(?:→|->|至|到)\s*payment went through\s*[)）]?\s*"
    r"(?:耗时|时长|间隔|等待|延迟|时延)\s*[:：]?\s*(?:约\s*)?",
    re.IGNORECASE | re.ASCII,
)
_UNSUITABLE = re.compile(
    r"如果|假如|可能|假设|也许|或许|已解释|已经说明|已定位|已查明|已核实|无需|解释了|已覆盖|已排除|"
    r"不成立|撤回|更正|引用|反例|完全解释|误认为|原以为|未发生|并非|不包括|不包含|有误|已经解释|已充分解释|由.+解释|解释清楚|已归因|"
    r"发起支付|支付前|支付开始|支付入口|调用支付|支付后|支付完成后|换汇后|报价后|换汇结束|报价结束|"
    r"支付之前|支付之后|末次换汇|返回后|Charge|GetQuote|GetProduct|Convert|[“”「」]|before|after",
    re.IGNORECASE,
)
_INDEPENDENT = re.compile(
    r"不排除|未排除|未能排除|不能排除|不应排除|不一定|不确定|无法|尚需|待核|保留|不代表|不意味着|不能由|不能说|不能据|仍需|仍有可能|"
    r"不能证明|可能|暂无定论|缺少|撤回|更正|[?？]|同一|同笔|同单|同次|逐笔|逐次|延迟|耗时|"
    r"时延|毫秒|追踪|调用方|调用链|链路|网络|时钟|分位|[0-9]\s*ms|trace|span|p[0-9]{2}",
    re.IGNORECASE,
)
_NAME = re.compile(
    r"(?:boutique/)?(?:(?:deployments?|deploy|services?|svc)/)?([a-z0-9-]+)", re.IGNORECASE | re.ASCII
)


def _interval(item):
    if (
        type(item) is not str
        or len(item) > 512
        or not item.isprintable()
        or not re.match(r"^checkoutservice\b", item.strip(), re.ASCII)
        or _UNSUITABLE.search(item)
        or len(edges := list(_EDGE.finditer(item))) != 1
        or len(_RANGE.findall(item)) != 1
    ):
        return None
    edge = edges[0]
    clause = re.split(r"[，,;；。！？?\n]", item[edge.end() :].lstrip(" ，,"), 1)[0]
    if len(clause) > 80 or "后" in clause or not (m := _RANGE.search(clause)):
        return None
    if not re.search("间隔|时长|等待|耗时|延迟|时延|内部", item[: edge.end()] + clause):
        return None
    start, end = map(int, m.groups())
    return (start, end) if start < end else None


def _objects(name):
    if type(name) is not str or len(name) > 512 or not name.isprintable():
        return []
    names = []
    for part in re.split(r"\s*[,，、]\s*", name.strip()):
        if not (m := _NAME.fullmatch(part)) or trajectory.services(m[1]) != [m[1]]:
            return []
        names.append(m[1])
    return names if len(names) == len(set(names)) else []


def _paid_endpoint(report):
    gaps = [item for item in report.get("unexplained", []) if _interval(item)]
    if len(gaps) != 1:
        return False
    text = gaps[0].strip()
    return bool((duration := _RANGE.search(text)) and _THROUGH_CHARGE.fullmatch(text[: duration.start()]))


def _questions(report):
    # An exclusion can name several services. Keep one question per field,
    # even when several dependencies share that field. Do not duplicate a root.
    roots = {
        name for item in report.get("root_causes", ()) for name in trajectory.object_services(item["object"])
    }
    items = report.get("not_causes", [])
    claims = [trajectory.object_services(item["object"]) for item in items]
    paid = _paid_endpoint(report)
    for i, item in enumerate(items):
        reason = item.get("why")
        names = _objects(item["object"])
        if (
            not names
            or type(reason) is not str
            or len(reason) > 512
            or not reason.isprintable()
            or _INDEPENDENT.search(reason)
            or not re.search("日志|logs?", reason, re.IGNORECASE)
            or not re.search(
                r"(?:无|没有|未见|看不到|没看到|未发现).{0,12}(?:错误|报错|异常|error)|日志正常",
                reason,
                re.IGNORECASE,
            )
        ):
            continue
        # Extra evidence and claims limited to errors are outside this check.
        dependencies = trajectory.PRE_PAYMENT
        if (
            paid
            and set(item) == {"object", "why"}
            and not re.search(
                r"仅|只|限于|不含|除外|无法|时刻|时间戳|计时|历时|用时|用去|较慢|慢调用", reason
            )
        ):
            dependencies = (*dependencies, "paymentservice")
        relevant = [
            name
            for name in dependencies
            if name in names and name not in roots and sum(name in c for c in claims) == 1
        ]
        if relevant:
            yield {"field": f"not_causes.{i}.why", "objects": len(names), "review": relevant}


def _claim(report):
    gaps = [(i, span) for i, item in enumerate(report.get("unexplained", [])) if (span := _interval(item))]
    if len(gaps) != 1 or not (questions := list(_questions(report))):
        return None
    i, span = gaps[0]
    return {"field": f"unexplained.{i}", "range_ms": list(span), "questions": questions}


def _timing(text, pod, window, shown, claim):
    if not 4 <= shown <= 256 or not (rows := checkout_markers._read(text, pod)):
        return None
    stamps, kinds = rows
    if len(stamps) != shown or not window[0] <= stamps[0] <= stamps[-1] < window[1]:
        return None
    if any(a >= b for a, b in pairwise(stamps)):
        return None
    if 2 in kinds and (not checkout_markers._blocks(kinds) or any(k not in (0, 1, 2) for k in kinds)):
        return None
    indices = [i for i, k in enumerate(kinds) if k != 2]
    candidates = checkout_pairing._pairings([kinds[i] for i in indices])
    if not candidates or len(candidates[0]) < 2:
        return None
    valid = 0
    for pairs in candidates:
        gaps = [stamps[indices[end - 1]] - stamps[indices[start - 1]] for start, end in pairs]
        nearest = [(v + _MS // 2) // _MS for v in (min(gaps), max(gaps))]
        valid += int(nearest == claim["range_ms"])
    if not valid:
        return None
    return {"pairs": len(candidates[0]), "possible": len(candidates), "compatible": valid}


def _source(history, claim):
    turns, _ = dispatch_review._inventory(history, complete=True)
    if any(
        m["role"] != "tool" and (m["role"] != "assistant" or not m.get("tool_calls"))
        for m in history[next(i for i, m in enumerate(history) if m["role"] == "assistant") :]
    ):
        return None
    replies = (m["tool_call_id"] for m in history if m["role"] == "tool")
    returned = {cid: i for i, cid in enumerate(replies, 1)}
    anchor = None
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        if fn["name"] != "fetch_pod_logs":
            continue
        args = query_review._object(fn["arguments"])
        if log_stages._scope(args) != _CO:
            continue
        pod = args["pod_name"]
        if anchor or not log_control._identified(args["namespace"], pod, _CO):
            return None
        text, counts, window = series_followup._page(req, reply, args)
        # Resolve a relative duration against the original tool execution
        # time already checked by _page. This never authorizes a repeat.
        if len(text) > 1_000_000:
            return None
        start, end = args["start_time"], args["end_time"]
        relative = bool(start and start.startswith("-") and not end)
        if relative:
            if window[1] - window[0] != -int(start) * NS:
                return None
        elif window != (timestamp_ns(start), timestamp_ns(end)):
            return None
        if not (comparison := _timing(text, pod, window, counts["shown"], claim)):
            return None
        anchor = {
            **pos,
            "returned": returned[req["id"]],
            "shown": counts["shown"],
            "omitted": counts["available"] - counts["shown"],
            "filtered": bool(args["filter"] or args["exclude_filter"]),
            "relative": relative,
            **comparison,
        }
    if anchor:
        return {"turn": turns + 1, "source": anchor}


def review(history, pending):
    """Require a report question plus compatible, verified visible checkout markers."""
    try:
        if not (report := cart_claim._report(pending)) or not (claim := _claim(report)):
            return None
        if not (source := _source(history, claim)):
            return None
        return {"version": 1, "state": "check_only", **claim, **source}
    except (*dispatch_review._INVALID, ArithmeticError, StopIteration):
        return None


def public(note):
    """Use only method names from a fixed vocabulary in the evidence checklist."""
    if not note:
        return None
    return {
        **note,
        "questions": [
            {"field": q["field"], "objects": q["objects"], "methods": [_METHODS[k] for k in q["review"]]}
            for q in note["questions"]
        ],
    }


def describe(note):
    if not note:
        return ""
    src = note["source"]
    low, high = note["range_ms"]
    caveat = "日志经过筛选。" if src["filtered"] else ""
    if src["omitted"]:
        caveat += f"另有 {src['omitted']} 行未显示。"
    match = (
        "页内只有一种配法，最短和最长间隔四舍五入后符合该范围。"
        if src["possible"] == 1
        else f"在 {src['possible']} 种页内配法中有 {src['compatible']} 种的最短和最长间隔四舍五入后符合该范围。"
    )
    lines = [
        (
            f"请核对 {note['field']} 中的 {low}–{high} 毫秒。下单日志（调用 {src['issued']}，回包 {src['returned']}）"
            f"从 PlaceOrder 开始到支付通过，按先后顺序可配 {src['pairs']} 组。{match}"
        ),
        f"{caveat}时间相容不能确认同一笔订单。到支付通过为止的间隔包含等待 Charge 的时间，不能把整段当成支付前准备。",
    ]
    conversion = False
    for question in note["questions"]:
        methods = question.get("methods") or [_METHODS[k] for k in question["review"]]
        conversion |= "Convert" in methods
        deps = "、".join(methods)
        lines.append(
            f"请复核 {question['field']}（共 {question['objects']} 个对象）中涉及 {deps} 的排除依据。"
        )
    lines.append("无报错也可能有等待。先核对同一订单发起 Charge 的时刻，再看各次下游调用的起止。")
    if conversion:
        lines.append("请分开核实每行商品的换汇和运费换汇。")
    return "".join(lines)
