"""Local symptom coverage, independent of labels. Never edit or execute a diagnosis."""

from __future__ import annotations

import re
from decimal import Decimal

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
        if msg.get("role") == "user" and isinstance(text, str):
            lines.extend(text.splitlines())
    return lines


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


def monitor(record):
    """Derive bounds from the rendered message, never from hidden harness metadata."""
    candidates = [line[len(MARKER) :] for line in _user_lines(record) if line.startswith(MARKER)]
    if len(candidates) != 1 or not (m := SUMMARY.fullmatch(candidates[0])):
        return None
    seconds, requests, slow, share, http5, median, orders, failures, cards = m.groups()
    n, s, h, k, f, c = map(int, (requests, slow, http5, orders, failures, cards or 0))
    # Every 5xx is either a non-checkout request or a failed checkout in both schemas.
    if not (int(seconds) > 0 and n > 0 and s <= n and h <= n - k + f and c <= h and c <= f <= k <= n):
        return None
    if (
        Decimal(share) > 100
        or abs(Decimal(share) - Decimal(100 * s) / n) > Decimal("0.11")
        or (not k and median)
    ):
        return None
    # Both the historical upper median and today's ordinary median imply at least ceil(n/2)
    # observations at or above the unrounded median. Skip the ambiguous rounding boundary.
    minimum = (k + 1) // 2 if median and Decimal(median) > 180 else 0
    if minimum > s:
        return None
    return {
        "seconds": int(seconds),
        "requests": n,
        "slow": s,
        "http_5xx": h,
        "orders": k,
        "failed": f,
        "card_refusals": c,
        "slow_outside_checkout_min": max(0, s - k),
        "slow_without_http_5xx_min": max(0, s - h),
        "slow_checkout_not_failed_min": max(0, minimum - f),
    }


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
        f"用户侧摘要覆盖约 {m['seconds']} 秒，共 {m['requests']} 个请求，慢请求 {m['slow']} 个，"
        f"5xx 有 {m['http_5xx']} 个。下单 {m['orders']} 次，其中 {m['failed']} 次计为失败。",
        "",
    ]
    if m["slow_outside_checkout_min"]:
        lines.append(f"- 即使每次下单都慢，仍至少有 {m['slow_outside_checkout_min']} 个慢请求来自其他接口。")
    if m["slow_without_http_5xx_min"]:
        lines.append(f"- 即使每个 5xx 都慢，仍至少有 {m['slow_without_http_5xx_min']} 个慢请求没有返回 5xx。")
    if m["slow_checkout_not_failed_min"]:
        lines.append(f"- 根据下单中位耗时，至少有 {m['slow_checkout_not_failed_min']} 次下单慢且未计为失败。")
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
                f"原报告 {ev['claim']} 将其列为次要根因，同时写明对目标延迟贡献为零。"
                f"调用 #{ev['call']} 可核对{signal}，第 {ev['visible_from']} 轮起可见。"
                "保留对失败请求的说明，另核对事件是否落在事故窗口、是否有共同诱因。"
                "日志无法单独证明延迟贡献为零或上述归因成立。原报告和判分保持不变。",
            ]
        )
    return "\n".join(lines) + "\n"
