"""Conservative eligibility for a *single* secondary latency statement and its visible counts."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from triage import latency_sensitivity, symptom_scope
from triage.trajectory import parse_report

_END = re.compile(
    r"[；。][ \t]*对(?P<checkout>下单(?:[ \t]*[0-9]{1,9}(?:\.[0-9]{1,3})?[ \t]*ms)?[ \t]*)?"
    r"延迟的?贡献为?[ \t]*0(?:\.0+)?(?:%|％|ms|毫秒)?[。.]?[ \t]*\Z"
)
_intro = r"(?:仅|只)?(?:解释|说明)了?[ \t]*"
_count = r"([1-9][0-9]{0,8})"
_rate = r"((?:100|[1-9]?[0-9])(?:\.[0-9]{1,3})?)[%％]"
_CARD = re.compile(_intro + r"1\s*个\s*HTTP\s*500")
_TOTALS = re.compile(
    _intro
    + r"用户侧\s*"
    + _count
    + r"\s*个请求中(?:那|的|有)?\s*1\s*个\s*HTTP\s*500\s*（"
    + _rate
    + r"）\s*(?:和|与|及)\s*"
    + _count
    + r"\s*笔下单中(?:那|的|有)?\s*1\s*笔失败\s*（"
    + _rate
    + r"）"
)
_burst = _count + r"\s*个\s*/cart\s+(?:HTTP\s*)?500"
_CART = re.compile(_intro + r"监控窗口之?外的\s*" + _burst)
_TRAILING = re.compile(
    _intro
    + r"(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\s*(?:那|的)?\s*)?"
    + _burst
    + r"(?P<qualifier>（(?:占全部请求\s*"
    + _rate
    + r"，且)?(?:在用户\s*(?P<seconds>[1-9][0-9]{0,5})\s*秒)?监控窗口之?外）)"
)
_CONFLICT = re.compile(
    r"独立|复测|对照|干预|核实过|已(?:核验|校验|核对|验证|证实)|贡献|额外等待|排队|造成等待|"
    r"引起.{0,5}延迟|实测影响|因果|撤回|作废|引用|示例|更正|假设|外部证据|时钟偏差|对比实验"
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


def _ambiguous_context(rest, timing):
    method, path = timing["method"], timing["path"]
    if method not in ("POST", "GET") or path not in ("/cart", "/cart/checkout"):
        return True
    # Check decoded strings including qualifiers in nested evidence. A JSON
    # serialization inserts escape sequences between e.g. "POST" and "/cart".
    pending, fragments = [rest], []
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for key, part in value.items():
                if key.lower() in ("method", "http.req.method") and part != method:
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
    for match in _VERB.finditer(context):
        if match["verb"].upper() != method or match["route"] not in (None, path):
            return True
    return any(match[0] != path for match in _CART_PATH.finditer(context))


@dataclass(frozen=True)
class Claim:
    kind: str
    target: str
    start: int
    end: int
    rates: tuple[str, ...] = ()


def _rate_matches(value, total):
    if total < 1:
        return False
    expected = Decimal(value)
    unit = Decimal(1).scaleb(expected.as_tuple().exponent)
    return (Decimal(100) / total).quantize(unit, rounding=ROUND_HALF_UP) == expected


def identify(record, timing):
    """Do not infer edit authority from a regex hit, a saved draft, or privately collected context."""
    report = parse_report(record)
    if not report or not latency_sensitivity._initial(record):
        return None
    index = int(timing["claim"].split(".")[1])
    if index >= len(report["root_causes"]):
        return None
    item = report["root_causes"][index]
    text = item.get("explains")
    if (
        item.get("role") != "secondary"
        or type(text) is not str
        or len(text) > 280
        or any(not ch.isprintable() and ch != "\t" for ch in text)
        or not (tail := _END.search(text))
    ):
        return None
    rest = {k: v for k, v in item.items() if k != "explains"}
    method = timing["method"]
    if _ambiguous_context(rest, timing):
        return None
    subject = "下单延迟" if tail["checkout"] else "延迟"
    prefix = text[: tail.start()].strip()
    count = timing["failed"]["count"]
    stats = symptom_scope.monitor(record)
    if not stats:
        return None
    if timing["kind"] == "card_rejection" and method == "POST" and count == 1:
        if _CARD.fullmatch(prefix):
            return Claim("card", subject, tail.start(), len(text))
        if m := _TOTALS.fullmatch(prefix):
            n, p, k, q = m.groups()
            if (
                int(n) == stats["requests"]
                and int(k) == stats["orders"]
                and _rate_matches(p, int(n))
                and _rate_matches(q, int(k))
            ):
                return Claim("card_counts", subject, 0, len(text), (p, q))
    if timing["kind"] == "http_500_burst" and stats["http_5xx"] == 0:
        if (m := _CART.fullmatch(prefix)) and int(m[1]) == count:
            return Claim("cart", subject, 0, len(text))
        if (m := _TRAILING.fullmatch(prefix)) and (
            int(m[1]) == count
            and (not m["seconds"] or int(m["seconds"]) == stats["seconds"])
            and (not m[3] or Decimal(m[3]) <= 100)
        ):
            # Retain the original locator verbatim in the private context only.
            start = text.index("（")
            return Claim("cart_counts", subject, start, len(text))
    return None
