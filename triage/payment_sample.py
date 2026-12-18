"""Check one explicit payment handoff median, independently of any rewrite or incident label."""

from __future__ import annotations

import re

from triage import cart_claim, decision_context, decision_sample, dispatch_review

# A scope includes who initiated the interval. "发起支付" may precede "发出支付请求".
# Never silently erase the sender or extend receipt to processing or completion.
_EDGE = re.compile(
    r"(?:(?:从|自)(?P<sender>[\u4e00-\u9fffA-Za-z_-]{0,14}?)(?P<verb>发起|发出|发送)"
    r"(?P<operation>支付|扣款)?(?:请求)?|(?P<subject>支付|扣款)(?:请求)?(?P<action>发起|发出|发送))"
    r"(?:到|至|→|->)(?P<target>支付(?:服务)?)(?P<receipt>收到|接收)(?:请求)?"
)
_COUNT = re.compile(
    r"(?<![0-9.])(?P<n>[1-9][0-9]{0,2})(?P<unit>笔(?:支付请求|请求|订单)?|单|个订单|次(?:支付)?请求)"
)
_ALL = re.compile(r"(?:全部|共计|合计|共|所有)$")
_GAP = re.compile(r"(?:均已匹配两端日志)?[,，:：]?(?:按(?:发出|下单|时间)顺序记录的)?")
_SUBSET = re.compile(
    r"华[东西南北中]|[东西南北]区|地区|区域|[区组池]|新旧|当日|今日|昨[天日]|今[天晚]|上午|下午|"
    r"分钟|小时|秒内|[0-9]+[:：点时]|时段|[前后][0-9]|初次|首次|重试|重发|补发|首发|[都均]为"
)
_THIS = re.compile(r"(?:这(?:批|组)?|该(?:批|组)|上述|以上|本(?:次|轮|批|组)|全部)$")
_CONFLICT = re.compile(
    r"另一|其他|另选|不同|切换[前后]|[前后]一批|首批|末批|上批|上轮|上次|对照|灰度|"
    r"仅|部分|样例|例如|示例|假设|如果|可能|抽样|采样|节选|摘录|只列|最慢|最快|缺失|"
    r"无法|不完整|不全|不可|不能|不是|尚未|未能确认|不确定|并非|挑出|挑选|举例|疑似|"
    r"直方图|估算|大约|约为|大概|近似|取整|四舍五入|时窗|取样|基线|正常时|平时|原文|引用|[?？]"
)
_RETRACT = re.compile(
    r"误写|有误|结论.{0,6}错误|已撤回|撤销|否认|被推翻|作废|反例|更正|纠正|勘误|不采信|不可信|"
    r"误报|不代表|旧版|初报|旧报告|单位.{0,4}(?:错|改|反)|应为|实际为|两组|不同批|不同窗口"
)
_UNIT = r"(?:ms|毫秒)"
_VAL = r"(?:0|[1-9][0-9]{0,8})"
_NUMBER = re.compile(rf"({_VAL})({_UNIT})?")
_LABEL = r"(?:的)?(?:(?:耗时|间隔|等待时间|时延|延迟)(?:的)?)?"
_MEDIAN = re.compile(
    rf"{_LABEL}(?:实测)?(?:中位数|中位耗时|中位时延)(?:为|是|达到|升至|[:：=])"
    rf"(?P<value>{_VAL}){_UNIT}"
    r"(?:[,，](?:延迟|耗时|时延|等待)(?:主要)?(?:发生|集中|花)在(?:此|这|该)一?(?:段|阶段|区间))?[。.]?"
)
_VALUES = re.compile(
    rf"(?:的)?(?:全部|完整)?(?:耗时|间隔|时延|延迟|等待时间)?(?:记录|数据)?"
    rf"(?P<before>[（(](?:单位[:：]?)?{_UNIT}[）)])?"
    rf"(?:按(?:下单|发出|时间)顺序|依次|逐笔|分别)?(?:为|是|[:：])[:：]?"
    rf"(?P<values>[0-9][0-9ms毫秒、，/|和与]{{3,15000}})"
    rf"(?P<after>(?:，单位(?:为|[:：])?|[（(]单位[:：]?){_UNIT}[）)]?)?[。.]?"
)
_QUANTILE = re.compile(r"中位|分位|p[0-9]")
_EXTRA = re.compile(r"[0-9](?:毫秒|ms)?[/、，|][0-9]")
_GROUP = re.compile(r"本次|本轮|本批|本组|这轮|这次")


def _numbers(tail, count):
    found = _VALUES.fullmatch(tail)
    if not found or count < 3:
        return None
    parts = re.split("[、，/|和与]", found["values"])
    if len(parts) != count:
        return None
    values = []
    units = []
    for part in parts:
        match = _NUMBER.fullmatch(part)
        if not match:
            return None
        values.append(int(match[1]))
        units.append(bool(match[2]))
    external = int(bool(found["before"])) + int(bool(found["after"]))
    if external == 1 and not any(units):
        return values
    if external == 0 and (all(units) or (not any(units[:-1]) and units[-1])):
        return values
    return None


def _measurement(text, *, sample):
    text = decision_sample._normalize(text)
    if not text or len(text) > 16384 or _CONFLICT.search(text):
        return None
    edges = list(_EDGE.finditer(text))
    if len(edges) != 1:
        return None
    edge = edges[0]
    left, right = text[: edge.start()], text[edge.end() :]
    counts = list(_COUNT.finditer(left))
    if len(counts) != 1:
        return None
    n = counts[0]
    prefix, gap = left[: n.start()], left[n.end() :]
    # Keep unconsumed qualifiers out of the join. A region, a window or an
    # attempt number can distinguish two equal-sized batches of payments.
    if not _GAP.fullmatch(gap) or _SUBSET.search(re.split(r"[，,。]", prefix)[-1]):
        return None
    count = int(n["n"])
    entity = n["unit"]
    if entity == "笔" and "订单" in left[: n.start()]:
        entity = "笔订单"
    if sample:
        if not (
            _ALL.search(prefix)
            or right.startswith(("的完整", "的全部", "完整", "全部"))
            or gap.startswith("均已匹配两端日志")
        ):
            return None
        value = _numbers(right, count)
    else:
        if not _THIS.search(prefix) or _QUANTILE.search(left):
            return None
        match = _MEDIAN.fullmatch(right)
        value = int(match["value"]) if match else None
    if value is None:
        return None
    sender, action, operation = (
        edge["sender"] or "",
        edge["verb"] or edge["action"],
        edge["operation"] or edge["subject"],
    )
    if not operation and sender.removesuffix("请求") in ("扣款", "支付"):
        sender, operation = "", sender.removesuffix("请求")
    begin = (sender, action, operation)
    groups = set(_GROUP.findall(left))
    if len(groups) > 1:
        return None
    key = (count, entity, begin, edge["target"], edge["receipt"])
    return key, next(iter(groups), None), value


def _facts(report):
    if (
        len(report["root_causes"]) != 1
        or report.keys() - {"root_causes", "explanation", "not_causes", "unexplained"}
        or report.get("not_causes")
        or report.get("unexplained")
    ):
        return None
    root = report["root_causes"][0]
    if root.keys() - decision_sample._ROOT or not root["object"].strip():
        return None
    if "confidence" in root and type(root["confidence"]) not in (float, int):
        return None
    evidence = root.get("evidence")
    items = [evidence] if type(evidence) is str else evidence
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        return None
    statements = {k: root[k] for k in ("cause", "explains") if k in root}
    rest = [report.get("explanation", ""), *(root[k] for k in ("object", "role", "mechanism") if k in root)]
    texts = [*items, *statements.values(), *rest]
    if any(type(t) is not str or _RETRACT.search(t) for t in texts):
        return None
    if sum(len(_QUANTILE.findall(t.lower())) for t in texts) != 1:
        return None
    sources = [(i, s) for i, s in enumerate(items) if _EXTRA.search(decision_sample._normalize(s))]
    if len(sources) != 1 or any(
        _EXTRA.search(decision_sample._normalize(s)) for s in (*statements.values(), *rest)
    ):
        return None
    index, s = sources[0]
    claims = [(k, t) for k, t in statements.items() if _QUANTILE.search(t.lower())]
    if len(claims) != 1:
        return None
    field, text = claims[0]
    data = _measurement(s, sample=True)
    claim = _measurement(text, sample=False)
    if not data or not claim or data[0] != claim[0] or (claim[1] and data[1] != claim[1]):
        return None
    ordered = sorted(data[2])
    i, j = (len(ordered) - 1) // 2, len(ordered) // 2
    if ordered[i] != ordered[j] or claim[2] == ordered[i]:
        return None
    basis = "evidence" if type(evidence) is str else f"evidence.{index}"
    return {
        "field": "root_causes.0." + field,
        "basis": "root_causes.0." + basis,
        "count": len(ordered),
        "rank": i + 1,
        **({"upper_rank": j + 1} if i != j else {}),
        "reported_ms": claim[2],
        "median_ms": ordered[i],
    }


def check(pending):
    try:
        if not cart_claim._pending_answer(pending) or len(pending["content"]) > 131072:
            return None
        if decision_context._preamble(pending["content"]).strip():
            return None
        if report := cart_claim._report(pending):
            return _facts(report)
    except dispatch_review._INVALID:
        return None
    return None
