"""Local symptom coverage, independent of labels. Never edit or execute a diagnosis."""

from __future__ import annotations

import re
from decimal import Decimal

from triage import traffic_scope
from triage.frontend_failures import burst_phrase, mentions_failure
from triage.trajectory import object_services, parse_report

# Only the fixed, rendered user-side measurement. Avoid hidden harness times, answer metadata,
# or guessed denominators based on a filtered tool page.
MARKER = "监控看到的用户侧情况："
SUMMARY = re.compile(
    r"最近 ([0-9]{1,6}) 秒前端处理了 ([0-9]{1,9}) 个请求：([0-9]{1,9}) 个超过 180 毫秒"
    r"（占 ([0-9]{1,3}\.[0-9])%；这个系统正常时没有请求超过 180 毫秒），"
    r"中位数 [0-9]+ 毫秒，90 分位 [0-9]+ 毫秒，99 分位 [0-9]+ 毫秒；"
    r"返回 500 的请求 ([0-9]{1,9}) 个；"
    r"(?:下单请求耗时中位数 ([0-9]{1,9}(?:\.[0-9]{1,3})?) 毫秒（正常时约 10 到 20 毫秒）；)?"
    r"下单 ([0-9]{1,9}) 次，失败 ([0-9]{1,9}) 次"
    r"(?:（其中 ([0-9]{1,9}) 次是支付服务拒收卡种，返回 400：只接受 VISA 或 MasterCard）)?。"
)
_HTTP_COUNTS = (
    r"计入用户侧的前端请求共 ([0-9]{1,9}) 个，其中 ([0-9]{1,9}) 个耗时 ≥180 毫秒"
    r"（约占 ([0-9]{1,3}\.[0-9])%）。请求耗时中位数 [0-9]+ 毫秒，90 分位 [0-9]+ 毫秒，99 分位 [0-9]+ 毫秒。"
    r"前端返回 HTTP 5xx 共 ([0-9]{1,9}) 次。"
    r"(?:下单请求耗时中位数 ([0-9]{1,9}(?:\.[0-9]{1,3})?) 毫秒。)?"
    r"下单 ([0-9]{1,9}) 次，失败 ([0-9]{1,9}) 次（非 2xx）。"
    r"(?:其中 ([1-9][0-9]{0,8}) 次前端 HTTP 500 对应卡种拒收（(?:按请求编号核对|缺少请求编号，按条数估算)）。)?"
    r"(?:浏览页面时，GET / 返回 4xx 共 (0|[1-9][0-9]{0,8}) 次，GET /cart 返回 4xx 共 (0|[1-9][0-9]{0,8}) 次。)?"
)
HTTP_SUMMARY = re.compile(r"最近 ([0-9]{1,6}) 秒" + _HTTP_COUNTS)
CLOCK_SUMMARY = re.compile(
    r"(?:" + "|".join(map(re.escape, traffic_scope.CLOCK_LABELS.values())) + r") ([0-9]{1,6}) 秒，" + _HTTP_COUNTS
)
ZERO = re.compile(
    r"(?:^|[；。])\s*对(?:下单(?:\s*[0-9]+(?:\.[0-9]+)?\s*ms)?\s*)?"
    r"延迟(?:的)?贡献(?:为)?\s*0(?:\.0+)?(?:%|％|ms|毫秒)?[。.\s]*$"
)


def _user_lines(record):
    messages = record.get("messages") or record.get("conversation_history") or []
    if not isinstance(messages, list):
        return []
    lines = []
    for msg in messages:
        if not isinstance(msg, dict):
            return []
        if msg.get("role") in ("assistant", "tool"):
            break
        text = msg.get("content")
        if msg.get("role") == "user":
            if isinstance(text, list) and len(text) == 1 and isinstance(text[0], dict) and text[0].get("type") == "text":
                text = text[0].get("text")
            if not isinstance(text, str):
                return []  # Ambiguous blocks can contain competing measurements.
            lines.extend(text.splitlines())
    return lines


def initial_inputs(record):
    """Check every nonempty transcript. An empty alias alone is no proof of the input."""
    keys = [k for k in ("messages", "conversation_history") if k in record]
    supplied = [record[k] for k in keys if record[k] is not None and record[k] != []]
    if keys and not supplied:
        yield []
    for history in supplied:
        yield _user_lines({"messages": history})


def _slow_complaint(record):
    lines = [line.strip() for line in _user_lines(record) if line.strip()]
    if sum(line.count("用户反馈：") for line in lines) != 1:
        return False
    index = next(i for i, line in enumerate(lines) if "用户反馈：" in line)
    # Only recognize the one-line complaint immediately preceding the measurement.
    # A continuation can introduce an additional failure even after "没有报错".
    if index + 1 >= len(lines) or not lines[index + 1].startswith(MARKER):
        return False
    text = lines[index].split("用户反馈：", 1)[1]
    return (
        text.count("没有报错") == 1
        and re.search(r"(?:^|但|也|[，,。；; ])没有报错", text) is not None
        and any(k in text for k in ("变慢", "很慢", "等很久"))
        and not re.search(
            r"失败|无法|超时|报错|错误|拒付|拒收|被拒|不成功|付不了|下不了|5[0-9][0-9]|"
            r"(?:不|未|没有|没|并非)(?:会|再|明显)?(?:变慢|很慢|等很久)",
            text.replace("没有报错", ""),
        )
    )


def match_summary(line):
    """Recognize a complete public template. Never combine fields across versions."""
    return CLOCK_SUMMARY.fullmatch(line) or HTTP_SUMMARY.fullmatch(line) or SUMMARY.fullmatch(line)


def monitor(record):
    """Derive bounds from the rendered message, never from hidden harness metadata."""
    result = monitor_bounds(record)
    return result[0] if result else None


def monitor_bounds(record):
    """Keep the feasible checkout range available for the local log comparison."""
    candidates = [line[len(MARKER) :] for line in _user_lines(record) if line.startswith(MARKER)]
    if len(candidates) != 1 or not (m := match_summary(candidates[0])):
        return None
    seconds, requests, slow, share, http5, median, orders, failures, cards = m.groups()[:9]
    pages = m.groups()[9:]
    refused = sum(int(v or 0) for v in pages)
    if pages and pages[0] is not None and not refused:
        return None
    n, s, h, k, f, c = map(int, (requests, slow, http5, orders, failures, cards or 0))
    # Every 5xx is either a non-checkout request or a failed checkout in both schemas.
    if not (
        (int(seconds) > 0 or m.re is CLOCK_SUMMARY)
        and n > 0
        and s <= n
        and refused <= n - k
        and c <= h <= n - k - refused + f
        and c <= f <= k <= n
    ):
        return None
    if (
        Decimal(share) > 100
        or abs(Decimal(share) - Decimal(100 * s) / n) > Decimal("0.11")
        or (not k and median)
    ):
        return None
    # x = number of slow checkouts. Other paths have only n-k slots.
    low, high = max(0, s - (n - k)), min(k, s)
    if median:
        p50 = Decimal(median)
        # Historical upper median or ordinary median. A displayed 180 could
        # have rounded up from a fast observation, so use counts alone there.
        if p50 > 180:
            low = max(low, (k + 1) // 2)
        elif p50 < 180:
            # For an even sample the two center values may straddle 180,
            # but if their mean is below 90 neither can reach 180.
            limit = k // 2
            if k % 2 == 0 and p50 * 2 < 180:
                limit -= 1
            high = min(high, limit)
    if low > high:
        return None

    # y = number of checkout 5xx. Refused cards count here, whereas some
    # other failed checkouts can be 4xx. At fixed x,y the minimum slow
    # non-5xx count is max(0,x-y) + max(0,s-h-(x-y)), matching by route.
    # Minimize over the admissible interval for x-y.
    min_5xx, max_5xx = max(c, h - (n - k - refused)), min(h, f)
    counts = {
        "seconds": int(seconds),
        "requests": n,
        "slow": s,
        "http_5xx": h,
        "orders": k,
        "failed": f,
        "card_refusals": c,
        "slow_outside_checkout_min": s - high,
        "slow_without_http_5xx_min": max(0, s - h, low - max_5xx, s - high - (h - min_5xx)),
        "slow_checkout_not_failed_min": max(0, low - f),
    }

    if refused:
        counts["page_4xx"] = refused
    return counts, (low, high)


def _classify(item, stats, observations):
    # Attribute a *statement* to its author. This never certifies its truth or independence.
    text = item.get("explains")
    if not isinstance(text, str) or not (zero := ZERO.search(text)) or item.get("role") != "secondary":
        return None
    if not stats["slow_without_http_5xx_min"] or not stats["slow_checkout_not_failed_min"]:
        return None
    cause = item.get("cause")
    if (
        not isinstance(cause, str)
        or not cause.strip()
        or item.get("confidence") not in (None, "high", "medium")
    ):
        return None
    statement = text[: zero.start()].strip()
    if not re.match(r"^(?:仅|只)?(?:解释|说明)", statement):
        return None
    # A different mechanism for an acknowledged symptom is fine. An alternative
    # explicitly tying that symptom to the target latency is not.
    if re.search(
        r"(?:导致|加剧|影响|贡献).{0,8}(?:用户|主诉|下单|页面)(?:延迟|耗时|变慢)",
        str(item.get("alternatives")),
    ):
        return None
    attribution = cause + " " + text
    if (
        stats["http_5xx"] == stats["failed"] == stats["card_refusals"] == 1
        and object_services(item["object"]) in (["paymentservice"], ["checkoutservice"], ["frontend"])
        and re.search(r"(?<![0-9.])1\s*个\s*HTTP\s*500(?=\s*(?:$|[，,；;。（(）)]))", text)
    ):
        matches = [
            e
            for e in observations
            if e["count"] == 1
            and e["path"] == "/cart/checkout"
            and mentions_failure("card_rejection", attribution, e)
        ]
    elif stats["http_5xx"] == 0:
        matches = []
        for e in observations:
            if not mentions_failure("http_500_burst", attribution, e):
                continue
            # Bind "outside" to this event, not a different deployment or failure.
            event = burst_phrase(e)
            if re.search(
                rf"(?:监控窗口(?:之)?外的\s*{event}|{event}\s*（[^（）；。]*监控窗口(?:之)?外）)$",
                statement,
            ):
                matches.append(e)
    else:
        return None
    return matches[0] if len(matches) == 1 else None


def inspect(record, trace, observations):
    """Suggest a separate display only. Do not change a cause, assign blame or infer a score."""
    stats = monitor(record)
    result = {"measurement": stats, "separate": []}
    if not stats or not _slow_complaint(record) or trace["state"] not in ("review", "no_flags"):
        return result
    # Explicitly check timing and attribution before using any independent frontend sample.
    allowed = {
        e["call"]: e["visible_from"]
        for e in trace["events"]
        if e["tool"] == "fetch_pod_logs"
        and e.get("service") == "frontend"
        and e.get("boutique")
        and e["status"] == "success"
        and e["visible_from"]
        and e["visible_from"] <= trace["turns"]
    }
    observations = [
        e for e in observations if e["call"] in allowed and allowed[e["call"]] == e["visible_from"]
    ]
    answer = parse_report(record)
    if not answer or not any(
        c.get("role") == "primary" and c["object"].strip() for c in answer["root_causes"]
    ):
        return result
    for i, item in enumerate(answer["root_causes"]):
        if ev := _classify(item, stats, observations):
            result["separate"].append({"claim": f"root_causes.{i}", **ev})
    if len(result["separate"]) > 1:
        result["separate"] = []  # More than one claim for a single eligible event.
    return result


def markdown(result):
    m = result["measurement"]
    if not m:
        return ""
    lines = [
        "## 监控数字能解释到哪里",
        "",
        (f"用户侧摘要标注 {m['seconds']} 秒，共 {m['requests']} 个请求，慢请求 {m['slow']} 个，"
        f"5xx 有 {m['http_5xx']} 个。下单 {m['orders']} 次，其中 {m['failed']} 次计为失败。"),
        "",
    ]
    if m.get("page_4xx"):
        lines.append(f"- 首页和购物车浏览共出现 {m['page_4xx']} 次 4xx。这部分请求也可能很慢。")
    if m["slow_outside_checkout_min"]:
        lines.append(f"- 至少有 {m['slow_outside_checkout_min']} 个慢请求来自下单以外的接口。")
    if m["slow_without_http_5xx_min"]:
        lines.append(f"- 至少有 {m['slow_without_http_5xx_min']} 个慢请求没有返回 5xx。")
    if m["slow_checkout_not_failed_min"]:
        lines.append(f"- 至少有 {m['slow_checkout_not_failed_min']} 次下单慢且未计为失败。")
    lines.extend(["", "这些下界可能重叠，不能相加。请求计数无法判断不同症状是否有共同原因。"])
    for ev in result["separate"]:
        signal = (
            "同一请求的拒卡错误和下单 500"
            if ev["kind"] == "card_rejection"
            else (f"{ev['count']} 个 {ev['path']} 500 在 {ev['span_ms']} 毫秒内完成")
        )
        lines.extend(
            [
                "",
                "### 建议把伴随现象单列",
                "",
                (f"原报告 {ev['claim']} 将其列为次要根因，同时写明对目标延迟贡献为零。"
                f"调用 #{ev['call']} 可核对{signal}，第 {ev['visible_from']} 轮起可见。"
                "保留对失败请求的说明，另核对事件是否落在事故窗口、是否有共同诱因。"
                "日志无法单独证明延迟贡献为零或上述归因成立。原报告和判分保持不变。"),
            ]
        )
    return "\n".join(lines) + "\n"
