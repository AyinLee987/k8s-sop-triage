"""Shared constraints on grouping a secondary symptom or qualifying its latency claim."""

from __future__ import annotations

import re
import unicodedata

_CONFLICT = re.compile(
    r"独立|复测|对照|干预|核实过|已(?:核验|校验|核对|验证|证实)|贡献|额外等待|排队|造成等待|"
    r"引起.{0,5}延迟|实测影响|因果|撤回|作废|引用|示例|更正|假设|外部证据|时钟偏差|对比实验"
)


# A symptom or change in latency inside one cause may conflict with a claim
# of no effect. A different mechanism such as route propagation delay alone
# does not say anything about the effect on user-facing requests.
_EFFECT = re.compile(
    r"拖慢|多等|变慢|延长|加剧|"
    r"(?:导致|引起|造成|增加|影响|使得|带来|带给|延误|延缓).{0,20}(?:等待|延迟|时延|耗时|响应时间|慢请求)|"
    r"(?:等待|延迟|时延|耗时|响应时间|慢请求).{0,12}(?:影响|增加|上升|增长|有关|相关|变长|恶化|升高|高于)|"
    r"(?:用户|主诉|下单|结账|订单|页面)(?:请求)?(?:的)?(?:延迟|时延|耗时|等待|慢请求)|"
    r"(?:增加|多耗|额外|多花|延误).{0,12}(?:毫秒|秒|ms)",
    re.IGNORECASE | re.DOTALL,
)


# An effect on a sample statistic can be exactly zero without implying a
# causal effect of zero. Do not rewrite a scoped comparison as the latter.
_SCOPE = re.compile(
    r"剔除|移除|去除|除去|扣除|排除|删(?:掉|去)|删除.{0,8}(?:样本|记录|该笔|订单|请求|拒卡|失败)|"
    r"抽样|样本|纳入|计入|不计|计数|计量|计算|重算|复算|重估|口径|分位|百分位|均值|平均|加权|"
    r"不变|保持不动|变化量|增量|差值|直接影响|仅限|只限|限定|仅指|只指|定义为|"
    r"(?:仅|只)(?:就|对|算|看|统计|考虑|讨论|衡量|评估|比较)|"
    r"(?:下单|结账|订单|整体|全局|用户|成功|延迟|时延).{0,10}中位|"
    r"中位.{0,10}(?:下单|结账|订单|整体|全局|用户|成功|延迟|时延)|"
    r"(?<![a-z])(?:p[0-9]{1,3}|median|percentile|quantile|remov(?:e|ed|ing)|excluding|without|unchanged)(?![a-z])",
    re.IGNORECASE | re.ASCII,
)
# ASCII boundaries keep "POST /cart请求" visible. Treat a different
# endpoint, child route or query string as ambiguous, even for the same verb.
_VERB = re.compile(
    r"(?<![a-z_])(?P<verb>GET|POST|DELETE|PUT|HEAD|PATCH|OPTIONS|TRACE|CONNECT)(?![a-z_])"
    r"(?:[\s:=]*(?P<route>/[a-z0-9._~%!$&'*+/?#@=-]*))?",
    re.IGNORECASE | re.ASCII,
)
_CART_PATH = re.compile(
    r"/cart(?:[/_.~%?#=-][a-z0-9._~%!$&'*+/?#@=-]*)?(?![a-z0-9_])", re.IGNORECASE | re.ASCII
)


def ambiguous(rest, method, path):
    """Check the other fields of one claim. A missing verb cannot support a stated one."""
    if method not in (None, "POST", "GET") or path not in ("/", "/cart", "/cart/checkout"):
        return True
    # Check decoded strings including qualifiers in nested evidence. A JSON
    # serialization inserts escape sequences between e.g. "POST" and "/cart".
    pending, fragments = [rest], []
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for key, part in value.items():
                if key.lower() in ("method", "http.req.method") and (not method or part != method):
                    return True
                if key.lower() in ("path", "route", "http.req.path") and part != path:
                    return True
                pending.extend((key, part))
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, str):
            if any(not ch.isprintable() and not ch.isspace() for ch in value):
                return True
            fragments.append(unicodedata.normalize("NFKC", value))
    context = " ".join(fragments)
    if _CONFLICT.search(context) or _SCOPE.search(context):
        return True
    if any(_EFFECT.search("".join(v.split())) for v in fragments):
        return True
    for match in _VERB.finditer(context):
        if match["verb"].upper() != method or match["route"] not in (None, path):
            return True
    return any(match[0] != path for match in _CART_PATH.finditer(context))
