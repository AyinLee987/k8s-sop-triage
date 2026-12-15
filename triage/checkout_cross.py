"""Local counterexamples to two universal claims about the final monitoring sample.

These counts are retrospective. They describe the completed HTTP requests that
entered the monitor, not individual users, successful purchases or causes.
"""

from __future__ import annotations

import re

from triage import observation_stats, remediate, traffic_scope
from triage.trajectory import parse_report


def count(rows):
    """Partition exactly the monitor's final, already filtered and deduplicated rows."""
    result = {"checkout": [0, 0, 0], "other": [0, 0, 0]}
    for row in rows:
        ms = row.took_ms
        if (
            not isinstance(row.path, str)
            or not row.path.startswith("/")
            or type(ms) not in (int, float)
            or not 0 <= ms < 2**63
        ):
            raise ValueError("invalid monitor completion")
        group = "checkout" if row.path == remediate.CHECKOUT else "other"
        result[group][0 if ms < 180 else 1 if ms == 180 else 2] += 1
    return result


def valid(matrix, stats) -> bool:
    """Check type, conservation and necessary rank constraints, not sample authenticity."""
    if not isinstance(matrix, dict) or set(matrix) != {"checkout", "other"}:
        return False
    if not isinstance(stats, dict) or stats.get("observation_error") or stats.get("invalid_requests"):
        return False
    n, k, s = (stats.get(key) for key in ("requests", "checkout_attempts", "slow_180ms"))
    if any(type(i) is not int for i in (n, k, s)) or not 0 < n < 2**63:
        return False
    for row in matrix.values():
        if type(row) is not list or len(row) != 3 or any(type(i) is not int or not 0 <= i <= n for i in row):
            return False
    a, b, c = matrix["checkout"]
    d, e, f = matrix["other"]
    if a + b + c != k or d + e + f != n - k or b + c + e + f != s:
        return False
    if (
        stats.get("observation_revision") == traffic_scope.OBSERVATION_REVISION
        and not observation_stats.consistent_slow_orders(stats, b + c)
    ):
        return False
    share = stats.get("share_slow")
    if type(share) not in (int, float) or share != round(s / n, 3):
        return False
    # The current checkout median is unrounded. For an even number of
    # checkouts the two central requests can straddle the threshold.
    median = stats.get("checkout_p50_ms")
    if k:
        if type(median) not in (int, float) or not 0 <= median < 2**63:
            return False
        if (median < 180 and 2 * a < k) or (median > 180 and 2 * c < k):
            return False
        if (median >= 180 and 2 * a > k) or (median <= 180 and 2 * c > k):
            return False
        if median < 90 and 2 * a == k:
            return False
    elif median is not None:
        return False
    # Overall quantiles use the rounded value at zero-based index int(n*q).
    # A displayed 180 can come from any of the three bins.
    previous = 0
    for name, q in (("p50_ms", 0.5), ("p90_ms", 0.9), ("p99_ms", 0.99)):
        value = stats.get(name)
        if type(value) is not int or not previous <= value < 2**63:
            return False
        previous = value
        index = min(n - 1, int(n * q))
        if (value < 180 and index >= a + d) or (value > 180 and index < n - c - f):
            return False
    return True


# Full-field allowlist. Never mine a substring of a quotation, a hypothesis,
# an exception, a causal narrative or another Pod's narrower sample.
_ANCHOR = re.compile(
    r"(?P<scope>(?:根据|按)?(?:本次|这次|本轮|当前)?(?:用户侧)?监控"
    r"(?:窗口|摘要|样本|统计|数据|口径)?(?:中|内|里|显示|的)?[，,:：]?)?"
    r"(?P<all>所有的?|全部的?)?"
    r"(?:(?P<num>[1-9][0-9]{0,8})(?:/(?P<den>[1-9][0-9]{0,8}))?[个次笔])?"
)
_LIMIT = r"(?:耗时)?(?P<cmp>>=|≥|大于等于|大于或等于|至少|不低于|超过|超|大于|>)180(?:ms|毫秒)"
_ALL = r"(?P<all>全都|全部|均|都|全)?"
_ORDER = r"(?:下单|/cart/checkout)(?:请求)?"
_ONLY = re.compile(rf"(?:慢请求|{_LIMIT}的?请求){_ALL}(?:是|为|来自|属于){_ORDER}(?:接口)?")
_EVERY = re.compile(rf"{_ORDER}{_ALL}(?:{_LIMIT}|(?:是|属于)?慢请求|很慢|慢)")


# Count clauses sometimes sit between two independent measurements. Keep the
# surrounding grammar affirmative and narrow instead of stripping qualifiers.
_TIME = r"[~≈约]?[0-9]+(?:\.[0-9]+)?(?:ms|毫秒)"
_DELTA = re.compile(
    r"(?:解释了(?:多出|额外)耗时(?:（[0-9.中位数为约≈~ms毫秒，,%]+）)?[：:])?"
    rf"(?:下单|首页|购物车)(?:耗时)?从{_TIME}(?:变为|升至|增至|降至){_TIME}"
)
_STEADY = re.compile(
    r"(?:浏览|购物车|首页|登录)(?:[/、](?:浏览|购物车|首页|登录))*"
    r"(?:不受影响|无变化|正常)(?:，因为它们不经过这一跳)?"
)


def _count_clause(sentence):
    if "；" not in sentence:
        return sentence
    parts = sentence.split("；")
    # Every other complete clause must itself match a measurement, so an
    # alternative claim, prior window, proviso or quotation forces abstention.
    claims = [p for p in parts if not (_DELTA.fullmatch(p) or _STEADY.fullmatch(p))]
    if len(claims) == 1 and _ANCHOR.match(claims[0])["den"]:
        return claims[0]
    return ""


def _assertion(text, n, k, slow):
    if not isinstance(text, str) or len(text) > 160 or re.search(r"[\r\n]|[0-9]\s+[0-9]", text):
        return None
    sentence = re.sub(r"[ \t　]", "", text).removesuffix("。")
    sentence = _count_clause(sentence)
    anchor = _ANCHOR.match(sentence)
    if not anchor["scope"] and not anchor["den"]:
        return None
    if anchor["den"] and int(anchor["den"]) != n:
        return None
    subject = sentence[anchor.end() :]
    for kind, pattern, total in (("only_checkout", _ONLY, slow), ("all_checkout_slow", _EVERY, k)):
        match = pattern.fullmatch(subject)
        if not match or not (anchor["all"] or match["all"]):
            continue
        if anchor["num"] and int(anchor["num"]) != total:
            return None
        op = match["cmp"]
        threshold = "monitor" if not op else "gt" if op in ("超过", "超", "大于", ">") else "ge"
        return kind, threshold
    return None


def _statements(report):
    yield "explanation", report.get("explanation")
    for i, cause in enumerate(report["root_causes"]):
        if cause.get("confidence") not in (None, "medium", "high"):
            continue
        for key in ("cause", "explains"):
            yield f"root_causes.{i}.{key}", cause.get(key)
        evidence = cause.get("evidence")
        if isinstance(evidence, list):
            for j, entry in enumerate(evidence):
                yield f"root_causes.{i}.evidence.{j}", entry


def inspect(record, trace, matrix):
    """Use the matched local poll only. Do not modify claims, permissions or scores."""
    from triage import route_prompt
    from triage.sample_match import _measurement

    if trace.get("state") not in ("review", "no_flags") or record.get("record_only"):
        return None
    report = parse_report(record)
    if not report:
        return None
    try:
        stats = _measurement(record)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not valid(matrix, stats) or not route_prompt.compatible(record, stats, matrix):
        return None
    eligible = None
    if route_prompt.marked(record):
        from triage import route_review

        eligible = route_review.private_claims(record, report, stats, matrix)
    n, k, slow = stats["requests"], stats["checkout_attempts"], stats["slow_180ms"]
    a, b, c = matrix["checkout"]
    _, e, f = matrix["other"]
    findings = []
    for field, text in _statements(report):
        claim = eligible.get(field) if eligible is not None else _assertion(text, n, k, slow)
        if not claim:
            continue
        kind, threshold = claim
        if kind == "only_checkout":
            denominator = c + f if threshold == "gt" else slow
            inclusive, strict = e + f, f
        else:
            denominator = k
            inclusive, strict = a, a + b
        counter = strict if threshold == "gt" else inclusive
        # A bare "slow" can refer to either the monitor's code or its wording.
        if not denominator or not counter or (threshold == "monitor" and not min(inclusive, strict)):
            continue
        findings.append(
            {
                "field": field,
                "kind": kind,
                "threshold": threshold,
                "denominator": denominator,
                "counterexamples": counter,
                "boundary_only": not min(inclusive, strict),
            }
        )
    if not findings:
        return None
    return {
        "version": 1,
        "requests": n,
        "orders": k,
        "slow_180ms": slow,
        "exactly_180ms": b + e,
        "findings": findings,
    }


def markdown(view):
    if not view:
        return ""
    lines = [
        "## 慢请求与下单的交叉核对",
        "",
        (
            f"本次监控共 {view['requests']} 笔请求，含 {view['orders']} 笔下单尝试。"
            f"统计按 ≥180 毫秒计入 {view['slow_180ms']} 笔，"
            f"其中 {view['exactly_180ms']} 笔恰好 180 毫秒。按“超过 180 毫秒”筛选会排除边界值。"
        ),
        "",
    ]
    for item in view["findings"]:
        total, exceptions = item["denominator"], item["counterexamples"]
        limit = ">180" if item["threshold"] == "gt" else "≥180"
        if item["kind"] == "only_checkout":
            detail = f"耗时 {limit} 毫秒的 {total} 笔请求中，{exceptions} 笔来自下单以外的接口。"
        else:
            detail = f"{total} 笔下单中，{total - exceptions} 笔耗时 {limit} 毫秒，另有 {exceptions} 笔未达到该条件。"
        scope = "若按监控口径定义慢请求，" if item["threshold"] == "monitor" else ""
        note = "差异仅涉及恰好 180 毫秒的请求，先核对阈值表述。" if item["boundary_only"] else ""
        lines.append(f"- `{item['field']}` 建议改为“{scope}{detail}”{note}")
    lines.extend(
        [
            "",
            "仅按采集时的私有汇总回看。不能据此判断因果或认定调查时已看到这些交叉计数。原报告和评分保持不变。",
        ]
    )
    return "\n".join(lines) + "\n"
