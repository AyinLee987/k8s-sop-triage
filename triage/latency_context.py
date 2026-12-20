"""Shared constraints on grouping a secondary symptom or qualifying its latency claim."""

from __future__ import annotations

import re
import unicodedata

from triage import holmes_io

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


# A top-level statistic or an unrelated time window is common in reports.
# Veto a wording change only when a comparison or explicit definition and
# its subject occur together. Never concatenate separate JSON fields.
_STATISTIC = re.compile(
    r"中位(?:数|值)?|分位|平均|均值|慢请求(?:率|比例|占比)|失败(?:率|比例|占比)|样本|"
    r"(?<![a-z])(?:p[0-9]{1,3}|median|percentile|quantile|mean|sample)(?![a-z])",
    re.IGNORECASE | re.ASCII,
)
_COMPARISON = re.compile(
    r"剔除|移除|去除|除去|扣除|删(?:除|掉|去)|排除.{0,8}(?:订单|记录|失败|拒卡|请求)|"
    r"重算|复算|纳入前后|计入前后|差值|变化量|保持不变|"
    r"(?<![a-z])(?:remov(?:e|ed|ing|al)|excluding|excluded|without|unchanged|recomputed)(?![a-z])",
    re.IGNORECASE | re.ASCII,
)
_DEFINITION = re.compile(
    r"仅指|只指|仅限|只限|限定为|定义为|口径为|表示的是|"
    r"(?:只|仅)(?:统计|计算|衡量|比较|考虑)|"
    r"(?<![a-z])(?:defined as|refers? only to|only measures?)(?![a-z])",
    re.IGNORECASE | re.ASCII,
)
_REFERENCE = re.compile(r"贡献|延迟|耗时|拒卡|慢请求|该数字|这里的零|latency|contribution", re.IGNORECASE)


def _scoped_sentence(normalized):
    compact = "".join(normalized.split())
    statistic = _STATISTIC.search(normalized) or _STATISTIC.search(compact)
    if statistic and (_COMPARISON.search(normalized) or _COMPARISON.search(compact)):
        return True
    return bool(
        (statistic or _REFERENCE.search(compact))
        and (_DEFINITION.search(normalized) or _DEFINITION.search(compact))
    )


def _sentences(text):
    return re.split(r"[。;!?\n\r]|\.(?=\s|$)", unicodedata.normalize("NFKC", text))


def scoped_comparison(text):
    """Require a comparison within one sentence, without deciding whether it is true."""
    return any(_scoped_sentence(sentence) for sentence in _sentences(text) if sentence)


def _fragments(report, index):
    parts = [report.get("explanation"), report.get("unexplained"), report.get("not_causes")]
    parts.extend(item for i, item in enumerate(report["root_causes"]) if i != index)
    while parts:
        part = parts.pop()
        if isinstance(part, dict):
            parts.extend(part.values())
        elif isinstance(part, list):
            parts.extend(part)
        elif isinstance(part, str):
            yield part


# Only explicit instructions about the current answer. A withdrawn previous
# draft or an invalid log line alone should not silence the present check.
_RETRACT = re.compile(
    r"(?:(?:下(?:面|述|方)|以下|本次|这份|本)(?:的)?(?:诊断|报告|回答|结论|答复|结果)?"
    r"(?:均|全部|现已|已)?(?:作废|撤回|无效|仅供示例|只是示例|请勿采用)|"
    r"(?:撤回|请勿采用|不要采用)(?:下述|以下|下面|本次|这份)(?:的)?(?:报告|回答|结论|诊断)|"
    r"仅供示例|(?:the\s+)?following (?:report|answer|diagnosis) is (?:withdrawn|an example))\s*[:：]?",
    re.IGNORECASE,
)
_LINK = re.compile(
    r"贡献|该数字|这里的零|这(?:些|笔|一笔|批)(?:记录|请求|订单|失败)|"
    r"失败(?:请求|记录|样本)|拒卡|/cart\b|"
    r"\b(?:contribution|failed requests?|these records|card decline)\b",
    re.IGNORECASE,
)
QUALIFIED = (
    "报告还提到样本比较或统计口径。请核对“零”是否只指统计量的变化。这里没有验证计算结果，也未将它计为走偏。"
)


def context(text, report, index):
    """A local limitation can preserve a review location without alleging a conflict."""
    fence = holmes_io.json_fence(text) if isinstance(text, str) else None
    preamble = text[: fence.body_start].rsplit(chr(96) * 3, 1)[0] if fence and fence.blocks == 1 else ""
    if any(_RETRACT.fullmatch(s.strip()) for s in _sentences(preamble)):
        return "withdrawn"
    for part in (preamble, *_fragments(report, index)):
        for sentence in _sentences(part):
            if _LINK.search(sentence) and _scoped_sentence(sentence):
                return "qualified"
    return None
