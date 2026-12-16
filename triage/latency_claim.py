"""Conservative eligibility for a *single* secondary latency statement and its visible counts."""

from __future__ import annotations

import json
import re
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
    rest = json.dumps({k: v for k, v in item.items() if k != "explains"}, ensure_ascii=False)
    method = timing["method"]
    if (
        _CONFLICT.search(rest)
        or method not in ("POST", "GET")
        or any(
            token.upper() != method
            for token in re.findall(r"(?<![A-Za-z_])(GET|POST|DELETE|PUT|HEAD|PATCH)\s*/cart\b", rest, re.IGNORECASE)
        )
    ):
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
