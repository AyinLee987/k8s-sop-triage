"""Locate a draft correction to an exact measured median. Never modify the report."""

from __future__ import annotations

import re
from decimal import Decimal

from triage import reported_series as series

# Locate the entire statement in the original Python string. The arithmetic
# reader compacts whitespace, so its offsets cannot be used to edit raw text.
_EXACT = re.compile(
    rf"实测[ \t]*(?:的[ \t]*)?(?:中位数?|p50(?![0-9]))(?:[ \t]*[为是:：=])?"
    rf"[ \t]*(?P<number>{series._NUMBER})[ \t]*{series._UNIT}",
    re.IGNORECASE | re.ASCII,
)
# Accept an independent user statistic after the measurement. Its figures
# (including repeated values) never participate in the span search.
_USER_TAIL = re.compile(
    rf"[，,。；;…]+(?:从而|并)?(?:解释了?|对应|体现为|相当于)?{series._USER_MEDIAN.pattern}"
    rf"(?:为|是|[：:=])?(?:大?约为?|[~～≈])?[0-9]+(?:\.[0-9]+)?{series._UNIT}"
    rf"(?:[、，,]p9[059] ?[0-9]+(?:\.[0-9]+)?{series._UNIT})?"
    rf"(?:[、，,](?:以及)?(?:>|≥|超过)[0-9]+{series._UNIT}的[0-9]+/[0-9]+"
    r"(?:（(?:慢请求|长尾)(?:几乎|基本)?全部是下单请求）)?)?"
    r"(?:[；。]不改变错误率（500为[0-9]+、[0-9]+次下单[0-9]+失败）"
    r"(?:，与['“]只是慢、不报错['”]一致)?)?[。.]?"
)
# Allow an independent technical explanation to exclude a mechanism,
# while preserving all other qualifications about the stated sample.
_MECHANISM_DENIAL = re.compile(
    r"(?<=[，,；;。])(?:故|因此)?(?:不是|并非)"
    r"(?:[a-z]{1,32}(?:全)?(?:出口|入口|整体)变慢|进程停顿(?:后集中放行)?|cpu限流|网络故障|服务重启)"
    r"(?=[。.]?$)"
)
_PERCENT_RANGE = re.compile(
    rf"(?P<lo>{series._PERCENT})(?:[%％]?{series._DASH}(?P<hi>{series._PERCENT}))?[%％][（(]$"
)
_DISPUTED = re.compile(
    r"引用|引述|转述|原话|原文|摘录|误引|存疑|有误|错误的|不实|有争议|未确认|不应|不得|"
    r"不能|不准|不对|非实测|不是|并非|不完整|不可靠|不可信|未核实|未经|待核|反例|否定|以.{1,32}为准|"
    r"只列|仅列|仅为|节选|子集|部分样本|示例|抽取|样例|估算|粗略|取整|"
    r"(?:另一|其他|不同)(?:组|批|段|时段|时间|窗口)"
)


def _compatible_share(match, median):
    """Abstain if no denominator in the stated range fits the unchanged percentage."""
    bounds = _PERCENT_RANGE.search(match["share"])
    if not bounds:
        return False
    lo, hi = Decimal(bounds["lo"]), Decimal(bounds["hi"] or bounds["lo"])
    small, large = int(match["low"]), int(match["high"])
    return lo <= hi and small <= large and lo * small <= 100 * median <= hi * large


def _span(text, observed, median):
    compact = series._compact(text)
    measured = series._MEASURED.match(compact)
    if not measured or not (raw := _EXACT.search(text)):
        return None
    head = measured[0]
    if measured["share"]:
        if (measured["share"][-1], head[-1]) not in (("（", "）"), ("(", ")")):
            return None
        if not _compatible_share(measured, median):
            return None
        head = head[:-1]
    if series._compact(text[: raw.end()]) != head or int(raw["number"]) != observed:
        return None
    tail = compact[measured.end() :]
    if tail not in ("", "。") and not _USER_TAIL.fullmatch(tail):
        return None
    if re.search(rf"(?<![0-9]){series._TIME}(?![0-9])", tail) or _DISPUTED.search(tail):
        return None
    return raw.span()


def _draft(root, item):
    measured = next((c for c in item["claims"] if c["field"] == "explains"), None)
    if not measured or measured["approximate"]:
        return None
    text = root["explains"]
    span = _span(text, measured["reported_ms"], item["median_ms"])
    if not span:
        return None
    # A separate qualification can revoke the link to the stated sample.
    evidence = root["evidence"]
    rows = [evidence] if isinstance(evidence, str) else evidence
    if _DISPUTED.search(series._compact(root["cause"])):
        return None
    for row in rows:
        text = _MECHANISM_DENIAL.sub("", series._compact(row))
        if _DISPUTED.search(text) or series._UNCERTAIN.search(text):
            return None
    claim = item["claim"]
    return {
        "field": f"{claim}.explains",
        "start": span[0],
        "end": span[1],
        "replacement": f"所列 {item['count']} 笔样本的中位数为 {item['median_ms']} 毫秒",
        "code": "series_median",
        "basis": f"{claim}.{item['source']}",
    }


def propose(report, view) -> list[dict]:
    """Require the exact arithmetic view of this report and return half-open spans."""
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("root_causes"), list)
        or not isinstance(view, dict)
        or type(view.get("version")) is not int
        or view["version"] != 1
        or type(view.get("report_turn")) is not int
        or view["report_turn"] < 1
    ):
        return []
    # Never resolve a field path supplied by the view. Derive paths, values,
    # ranges and exact/approximate flags again using the arithmetic reader.
    candidates = []
    for i, root in enumerate(report["root_causes"]):
        if not isinstance(root, dict) or not isinstance(root.get("object"), str):
            return []
        if item := series._item(i, root):
            candidates.append((root, item))
    if view.get("items") != [item for _, item in candidates]:
        return []
    return [
        edit
        for root, item in candidates
        if not series.both_exact(item) and (edit := _draft(root, item))
    ]
