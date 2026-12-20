"""Local symptom coverage, independent of labels. Never edit or execute a diagnosis."""

from __future__ import annotations

import re
from decimal import Decimal

from triage import latency_context, traffic_scope
from triage.boutique import SERVICES
from triage.frontend_failures import _failure_groups, burst_phrase, mentions_failure
from triage.holmes_io import history
from triage.log_time import NS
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
    messages = history(record) or []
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
    """Treat conflicting copies as missing evidence. Preserve old records with neither key."""
    if "messages" in record or "conversation_history" in record:
        yield _user_lines(record)


# Only accept a complete complaint. An arbitrary suffix can introduce an
# additional failure or withdraw the initial statement. Known rollout guesses
# are permitted as ticket context, never as observations or causal evidence.
_SLOW = re.compile(
    r"(?:商城页面明显变慢了，但没有报错；Pod 看起来都是正常的。"
    r"|(?:商城)?(?:页面|下单|浏览|购物车|支付|结账)(?:明显)?(?:变慢了?|很慢|要?等很久)[，,；;]\s*(?:但|也)?没有报错[。.]?"
    r"|商城时快时慢：大部分请求正常，偶尔有页面要等很久，没有报错。"
    r"|有用户反馈下单要等很久才成功，浏览商品和购物车基本正常；没有报错。"
    r"|有用户反馈商城变慢了，下单尤其慢；没有报错。)"
    r"(?:这个情况大概从十几分钟前开始。)?"
    r"(?:（(?:有同事说 (?P<released>[a-z0-9-]+) 刚发过版，可能是新版本有问题"
    r"|有人怀疑是 (?P<suspect>[a-z0-9-]+) 刚上的新版本"
    r"|网络组说这两天机房交换机在割接，可能是网络抖动)。）)?"
)


def _slow_complaint(record):
    # Later instructions or a second user message may withdraw the complaint.
    # The counts in the original summary can still be displayed separately.
    roles = [m.get("role") if isinstance(m, dict) else None for m in history(record) or []]
    if roles.count("user") != 1:
        return False
    user = roles.index("user")
    if any(r not in ("system", "developer") for r in roles[:user]) or any(
        r not in ("assistant", "tool") for r in roles[user + 1 :]
    ):
        return False
    lines = [line.strip() for line in _user_lines(record) if line.strip()]
    if sum(line.count("用户反馈：") for line in lines) != 1:
        return False
    index = next(i for i, line in enumerate(lines) if "用户反馈：" in line)
    # Only recognize the one-line complaint immediately preceding the measurement.
    # A continuation can introduce an additional failure even after "没有报错".
    if index + 1 >= len(lines) or not lines[index + 1].startswith(MARKER):
        return False
    prefix, _, text = lines[index].partition("用户反馈：")
    if prefix not in ("", "命名空间 boutique 里出了问题。"):
        return False
    match = _SLOW.fullmatch(text.strip())
    return bool(match and all(name in SERVICES for name in match.groups() if name is not None))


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


def _completion_second(text, stamps, count):
    """A named UTC second can veto an already unique burst, never choose among several."""
    if not re.search(r"\d\s*[:：]\s*\d", text):
        return True
    clocks = re.findall(r"(?<![0-9:])([0-9]{2}):([0-9]{2}):([0-9]{2})(?![0-9.:])", text)
    if len(clocks) != 1 or len(re.findall(r"\d\s*[:：]\s*(?=\d)", text)) != 2:
        return False
    h, m, s = map(int, clocks[0])
    if h >= 24 or m >= 60 or s >= 60:
        return False
    stamps = tuple(stamps)
    if len(stamps) != count or not stamps or any(type(t) is not int for t in stamps):
        return False
    second = stamps[0] // NS
    return second % 86400 == h * 3600 + m * 60 + s and all(t // NS == second for t in stamps)


def inspect(record, trace, observations):
    """Suggest a separate display only. Do not change a cause, assign blame or infer a score."""
    from triage import population_ranks

    stats = population_ranks.checked_counts(record)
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
    candidates = [
        (i, item, ev)
        for i, item in enumerate(answer["root_causes"])
        if (ev := _classify(item, stats, observations))
    ]
    # Count candidates before checking conflicts. Otherwise a contradictory
    # second account can make the surviving attribution appear unique.
    if len(candidates) != 1:
        return result
    i, item, ev = candidates[0]
    # The public observation does not contain the HTTP method. Resolve it
    # in the same visible evidence, without adding request IDs to the output.
    method, stamps = None, ()
    if "tool_calls" in record:
        from triage import latency_filters

        groups = [g for g in _failure_groups(record, trace["events"]) if g.fact == ev]
        if len(groups) != 1 or not latency_filters.archived(record, trace["events"], {ev["call"]}):
            return result
        method, stamps = groups[0].method, groups[0].members.values()
    if ev["kind"] == "http_500_burst" and not _completion_second(item["explains"], stamps, ev["count"]):
        return result
    rest = {**item, "explains": ZERO.sub("", item["explains"])}
    if not latency_context.ambiguous(rest, method, ev["path"]):
        context = latency_context.context(record.get("result", record.get("analysis")), answer, i)
        location = {"claim": f"root_causes.{i}", **ev}
        if context == "qualified":
            result["qualified"] = location
        elif context != "withdrawn":
            result["separate"].append(location)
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
    if reviewed := result.get("qualified"):
        lines.extend(
            [
                "",
                "### 核对报告中的统计口径",
                "",
                f"原报告 {reviewed['claim']}，调用 #{reviewed['call']}，第 {reviewed['visible_from']} 轮起可见。",
                latency_context.QUALIFIED,
            ]
        )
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
