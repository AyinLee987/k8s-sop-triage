"""Private log comparison. Keep all eligible page pairs independent of claims, labels and timing results."""

from __future__ import annotations

import re
from itertools import product

from triage import catalog_scope, recommendation_match
from triage.frontend_events import app_source
from triage.holmes_io import parse_object
from triage.log_pages import validated_pages
from triage.log_time import NS, timestamp_ns
from triage.recommendation_delay import WorkLimit, bound, interior
from triage.trajectory import _integer, observation_events

_MS = 10**6
_SKEW = 100 * _MS
_THRESHOLDS = (180, 500, 900)
_MISSING = 2
_REC = "recommendationservice"
_OTHER = ("view user cart", "order placed")


def _read(body, pod, service):
    """Allow only exact source prefixes and unambiguous current page records."""
    lines = []
    if len(body) > 1_000_000:
        return []
    for line in body.splitlines():
        line = line.removeprefix(f"{pod}/server: ")
        if not line.strip() or (service == "frontend" and line == "env platform is either empty or invalid"):
            continue
        row = parse_object(line)
        if (
            not app_source(row)
            or row.get("namespace", "boutique") != "boutique"
            or any(row.get(key, pod) != pod for key in ("pod", "pod_name"))
            or row.get("message") == "request error"
            or "time" in row
        ):
            return []
        lines.append(line)
    body = "\n".join(lines)
    if service == "frontend":
        return recommendation_match._front(body, include_other=True)
    return recommendation_match._recommend(body)


def _timed_page(params, footer, service, rows):
    """Decline on a clock conflict, without interpreting the application clock as a container clock."""
    when = []
    windows = []
    for line in footer.splitlines():
        if re.match(r"^\s*[-*]?\s*Query executed at\b", line, re.IGNORECASE):
            match = re.fullmatch(r"- Query executed at: (\S+) \(UTC\)", line)
            if not match or (stamp := timestamp_ns(match[1])) is None or not match[1].endswith(("Z", "+00:00")):
                return False
            when.append(stamp)
        if re.match(r"^\s*[-*]?\s*Log time range\b", line, re.IGNORECASE):
            match = re.fullmatch(r"- Log time range: (\S+) \(UTC\) to (\S+) \(UTC\)(?: \(.*\))?", line)
            if not match:
                return False
            windows.append(match.groups())
    if len(when) > 1 or len(windows) > 1:
        return False
    bounds = []
    for i, key in enumerate(("start_time", "end_time")):
        raw = params.get(key)
        echo = windows[0][i] if windows else None
        if raw in (None, ""):
            if echo is not None and not (i and echo == "now"):
                return False
            bounds.append(when[0] if i and when else None)
        elif (seconds := _integer(raw, -86400, 0)) is not None:
            if echo is not None and str(raw) != echo:
                return False
            bounds.append(when[0] + seconds * NS if when else None)
        else:
            stamp = timestamp_ns(raw)
            if stamp is None or (
                echo is not None and (not echo.endswith(("Z", "+00:00")) or timestamp_ns(echo) != stamp)
            ):
                return False
            bounds.append(stamp)
    start, end = bounds
    if start is not None and end is not None and start >= end:
        return False
    if when and end is not None and end > when[0]:
        return False
    # For frontend, the entry is checked to lie between start and completion.
    first = min(row[0] for row in rows)
    last = max(row[2 if service == "frontend" else 0] for row in rows)
    return (start is None or first >= start) and (end is None or last <= end)


def _compare(group, lists):
    # Both clock settings use the same cohort, including the zero-offset control.
    products = [row for row in group if row[-1] not in _OTHER]
    settings = (("joint", group, _SKEW), ("products", products, _SKEW), ("aligned", group, 0))
    return {
        name: [
            {
                "threshold_ms": ms,
                "min_pages": list(
                    bound(front, lists, skew_ns=skew, threshold_ns=ms * _MS, max_missing=_MISSING)
                ),
            }
            for ms in _THRESHOLDS
        ]
        for name, front, skew in settings
    }


def inspect(record, trace):
    """Attach only complete comparisons, irrespective of whether any lower bound is positive."""
    if trace.get("state") not in ("review", "no_flags"):
        return None
    params = {}
    events = observation_events(record, log_args=params)
    reported = trace.get("events")
    if not events or not isinstance(reported, list) or len(events) != len(reported):
        return None
    # The finished review can add follow-up annotations to earlier calls.
    # Only the linked event itself is evidence for a page.
    fields = ("call", "turn", "visible_from", "tool", "status", "service", "target")
    if any(event.get(k) != saved.get(k) for event, saved in zip(events, reported, strict=True) for k in fields):
        return None
    messages = record.get("messages") or record.get("conversation_history") or []
    if trace.get("turns") != sum(m.get("role") == "assistant" for m in messages if isinstance(m, dict)):
        return None
    image = catalog_scope.observed_images(record, events, trace["turns"])
    if not image:
        return None
    pods, version = image
    data = {service: [] for service in pods}
    for event, body, footer, counts in validated_pages(record, events, params, pods):
        call, service = event["call"], event["service"]
        if params[call]["pod_name"] != pods[service]:
            continue
        try:
            rows = _read(body, pods[service], service)
        except (ArithmeticError, ValueError, RecursionError):
            continue
        if rows and _timed_page(params[call], footer, service, rows):
            ref = {
                "call": call,
                "visible_from": event["visible_from"],
                "shown": counts[1],
                "omitted": counts[3],
            }
            data[service].append((ref, rows))
    if len(data["frontend"]) * len(data[_REC]) > 32:
        return None
    pairs = []
    for (fe, front), (rc, lists) in product(data["frontend"], data[_REC]):
        group = interior(front, lists, _SKEW)
        products = sum(row[-1] not in _OTHER for row in group)
        if not products:
            continue
        try:
            values = _compare(group, lists)
        except WorkLimit:
            return None
        pairs.append(
            {
                "context_from": max(ref["visible_from"] for ref in (version, fe, rc)),
                "frontend": fe,
                "recommendation": rc,
                "product_pages": products,
                "cart_pages": sum(row[-1] == "view user cart" for row in group),
                "order_pages": sum(row[-1] == "order placed" for row in group),
                "bounds": values,
            }
        )
    if not pairs:
        return None
    return {
        "report_turn": trace["turns"],
        "image_table": version,
        "version_hint": catalog_scope._VERSION,
        "skew_ms": _SKEW // _MS,
        "max_missing": _MISSING,
        "pairs": sorted(
            pairs, key=lambda p: (p["context_from"], p["frontend"]["call"], p["recommendation"]["call"])
        ),
    }


def markdown(report):
    lines = [
        "## 推荐服务打印列表后，商品页多久才结束",
        "",
        f"镜像表 #{report['image_table']['call']} 的版本标签为 {report['version_hint']}，最终报告在第 {report['report_turn']} 轮。以下推算以运行逻辑与该版本一致为条件。",
        "两侧没有可核实的共同请求编号。每个数字表示在相应假设下，至少有多少个商品页在列表打印后仍经历了指定时长才完成。",
        "联合配对假设目录稳定，下单成功页查询推荐时不排除商品。每笔未遗漏的请求各占一条不同的列表记录，同一页共用一个偏移量。",
        "遗漏数指纳入比较的请求中最多有几笔没有可配的列表。各格分别求最小值，未必能同时达到。无解表示没有满足条件的配法。",
    ]
    for item in report["pairs"]:
        fe, rc = item["frontend"], item["recommendation"]
        lines.extend(
            [
                "",
                (
                    f"前端 #{fe['call']} 显示 {fe['shown']} 行，省略 {fe['omitted']} 行。推荐服务 #{rc['call']} "
                    f"显示 {rc['shown']} 行，省略 {rc['omitted']} 行。第 {item['context_from']} 轮起能看到这些记录和版本标签。"
                ),
                (
                    f"固定样本含商品页 {item['product_pages']} 笔、购物车 {item['cart_pages']} 笔、下单成功页 {item['order_pages']} 笔。"
                    f"联合配对和仅配商品页都允许推荐时钟相对偏移 ±{report['skew_ms']} 毫秒。原时钟对照用同一批请求联合配对。"
                ),
                "",
                "| 配对范围 | 打印至完成 | 无遗漏 | 至多漏 1 笔 | 至多漏 2 笔 |",
                "| --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for key, label in (("joint", "联合"), ("products", "仅商品页"), ("aligned", "原时钟对照")):
            for row in item["bounds"][key]:
                cells = " | ".join("无解" if v is None else str(v) for v in row["min_pages"])
                lines.append(f"| {label} | ≥{row['threshold_ms']} 毫秒 | {cells} |")
    lines.extend(
        [
            "",
            "页面可能重叠，不能相加。实际时钟差和漏采数未知。若所有相关列表都可能缺失，这些片段无法给出正下界。",
            "建议用同一请求核对推荐 RPC 返回、后续逐次 GetProduct 及页面完成时间。间隔还可能包含传输、调度和渲染，不能直接归给商品目录或推荐服务。",
            "",
        ]
    )
    return "\n".join(lines)
