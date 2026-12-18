"""Read-only arithmetic for an explicitly complete, like-for-like payment interval.

A sample is sufficient to check its own stated median, never to infer the
service at fault or to license an edit. Remain silent on implicit transfers
between stages, different windows, percentile estimates and rounded claims.
"""

from __future__ import annotations

import re

from triage import cart_claim, decision_context, dispatch_review, reported_series

# Preserve the actual wording of both endpoints. In particular, initiating
# a request need not be the same instant as sending it on the wire.
_PHASE = (
    r"(?P<start>(?:扣款|支付)(?:请求)?(?:发起|发出|发送))"
    r"(?:→|->|至|到)(?P<end>支付(?:服务)?(?:收到|接收))"
)
_SIZE = r"(?P<count>[1-9][0-9]{0,2})(?P<kind>单|笔(?:订单)?|次(?:请求)?)"
_VALUE = r"(?:0|[1-9][0-9]{0,8})"
_UNIT = r"(?:毫秒|ms)"
_DATA = re.compile(
    rf"(?P<scope>本轮|这轮|本次|本批)?(?:全部|共计|总共|共|所有){_SIZE}[,，:：]?"
    rf"(?:从)?{_PHASE}(?:的)?(?:间隔|耗时|时延)?(?:依次|分别|逐笔|按顺序)?"
    rf"(?:为|是|[:：])[:：]?(?P<values>{_VALUE}(?:[/、]{_VALUE}){{2,998}}){_UNIT}[。.]?"
)
_CLAIM = re.compile(
    rf"(?:上述|这|这批|全部|以上|(?P<scope>本轮|本次|本批)全部){_SIZE}[,，]?(?:从)?{_PHASE}"
    rf"(?:的)?(?:(?:间隔|耗时|时延)(?:的)?)?(?:实测)?中位数(?:为|是|[:：=])(?P<ms>{_VALUE}){_UNIT}"
    r"(?:[,，](?:延迟|耗时|时延|等待)(?:主要)?(?:发生|集中|花)在(?:此|这|该)一?(?:段|阶段|区间))?[。.]?"
)
_OTHER = re.compile(
    r"[?？]|中位|分位|p[0-9]|直方图|监控|估算|约为|四舍五入|舍入|取整|近似|截断|"
    r"引用|原文|转述|示例|模拟|草稿|旧版|样例|假设|假如|如果|撤销|撤回|更正|纠正|"
    r"推翻|作废|反例|有误|错误|误写|并非|原先|否认|不|无效|删除|忽略|排除|存疑|"
    r"修订|版本|标反|实际为|实际是|单位|窗口|小时|分钟|时段|范围|批次|分组|两组|另一|其他组|"
    r"部分|节选|仅列|摘录|未列|省略|只列|最慢|最快|抽样|缺失|[0-9](?:单|笔|次)|"
    r"[0-9](?:ms|毫秒)?[/、][0-9]"
)
_ROOT = {"object", "role", "cause", "mechanism", "explains", "evidence", "confidence"}


def _normalize(text):
    if type(text) is not str or re.search(r"m[ \t]+s|毫[ \t]+秒", text, re.IGNORECASE):
        return ""
    return reported_series._compact(text)


def _match(report):
    if (
        len(report["root_causes"]) != 1
        or report.keys() - {"root_causes", "explanation", "not_causes", "unexplained"}
        or report.get("not_causes")
        or report.get("unexplained")
    ):
        return None
    root = report["root_causes"][0]
    if root.keys() - _ROOT or not root["object"].strip():
        return None
    if "confidence" in root and type(root["confidence"]) not in (float, int):
        return None
    basis = root.get("evidence")
    series = [basis] if type(basis) is str else basis
    if not isinstance(series, list) or not 1 <= len(series) <= 32:
        return None
    other = [root[k] for k in ("object", "role", "mechanism") if k in root]
    other.append(report.get("explanation", ""))
    samples, claims = [], []
    for i, text in enumerate(series):
        if found := _DATA.fullmatch(_normalize(text)):
            samples.append(("evidence" if isinstance(basis, str) else f"evidence.{i}", found))
        else:
            other.append(text)
    for key in ("cause", "explains"):
        if key not in root:
            continue
        if found := _CLAIM.fullmatch(_normalize(root[key])):
            claims.append((key, found))
        else:
            other.append(root[key])
    if (
        len(samples) != 1
        or len(claims) != 1
        or any(type(s) is not str or _OTHER.search(reported_series._compact(s)) for s in other)
    ):
        return None
    field, claim = claims[0]
    origin, sample = samples[0]
    if claim["scope"] and sample["scope"] != claim["scope"]:
        return None
    if any(sample[k] != claim[k] for k in ("count", "kind", "start", "end")):
        return None
    values = sorted(map(int, re.split(r"[/、]", sample["values"])))
    size = len(values)
    if size != int(sample["count"]):
        return None
    i, j = (size - 1) // 2, size // 2
    if values[i] != values[j] or values[i] == int(claim["ms"]):
        return None
    return {
        "field": "root_causes.0." + field,
        "basis": "root_causes.0." + origin,
        "count": size,
        "rank": i + 1,
        **({"upper_rank": j + 1} if i != j else {}),
        "median_ms": values[i],
        "reported_ms": int(claim["ms"]),
    }


def check(pending):
    """Never borrow evidence from an earlier draft, a prompt or a tool page."""
    try:
        if not cart_claim._pending_answer(pending) or len(pending["content"]) > 131072:
            return None
        if decision_context._preamble(pending["content"]).strip():
            return None
        if report := cart_claim._report(pending):
            return _match(report)
    except dispatch_review._INVALID:
        return None
    return None
