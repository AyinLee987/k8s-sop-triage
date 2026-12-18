"""Identify accidental numeric matches in user-visible frontend log results."""

from __future__ import annotations

import json
import re

from triage.frontend_failures import visible_log_pages
from triage.holmes_io import parse_object
from triage.trajectory import _current_app, observation_events

STATUS_PATTERN = r'"http\.resp\.status"\s*:\s*"?500"?\s*[,}]'

# Never execute an untrusted pattern. Only a small flat disjunction of known literals is eligible.
_ALARMS = frozenset(
    [
        "err",
        "error",
        "fail",
        "failure",
        "failed",
        "fatal",
        "warn",
        "warning",
        "panic",
        "timeout",
        "exception",
        "refused",
        "unavailable",
        "deadline",
    ]
)
_OTHER = frozenset(["500", "status", "checkout"])
_INSTANCE = re.compile(STATUS_PATTERN, re.IGNORECASE)
_BUCKETS = ("timestamp", "request_id", "both", "duration", "unclassified")


def refine(value):
    """Return a local follow-up for the specific HTTP status question, never a live rewrite."""
    if not isinstance(value, str) or not value.isascii() or len(value) > 200:
        return None
    words = value.split("|")
    tokens = {term.lower() for term in words}
    if words.count("500") != 1 or not tokens & _ALARMS or not tokens <= _ALARMS | _OTHER:
        return None
    return "|".join(STATUS_PATTERN if word == "500" else word for word in words)


def _attribute(text, row):
    if not row or "\\" in text:
        return "unclassified"
    count = text.count("500")
    # parse_object has already rejected duplicates and non-standard literals.
    # The filter matched the wire spelling. Reformatting 5e2 as 500.0 can
    # steal a hit from a message; 500e-1 would lose a real duration hit.
    if any(type(row.get(k)) is float for k in ("timestamp", "http.req.id", "http.resp.took_ms")):
        row = json.loads(text, parse_float=str)

    def hits(key):
        token = row.get(key)
        return str(token).count("500") if type(token) in (str, int) else 0

    times = hits("timestamp")
    identifiers = hits("http.req.id")
    if times + identifiers == count:
        if times and identifiers:
            return "both"
        return "timestamp" if times else "request_id"
    if hits("http.resp.took_ms") == count:
        return "duration"
    return "unclassified"


def _scan(body, args):
    pattern = args.get("filter")
    if not refine(pattern):
        return None
    # Whitelisted literal alternatives have no regular expression operators.
    others = re.compile("|".join(k for k in pattern.split("|") if k != "500"), re.IGNORECASE)
    rows = body.splitlines()
    counts = dict.fromkeys(_BUCKETS, 0)
    actual = 0
    for text in rows:
        if "500" not in text:
            continue
        try:
            row = parse_object(text)
        except (ValueError, RecursionError):
            row = {}
        status = row.get("http.resp.status")
        if row.get("message") == "request complete" and type(status) in (int, str) and str(status) == "500":
            actual += 1
        if others.search(text) or _INSTANCE.search(text):
            continue
        counts[_attribute(text, row)] += 1
    if not counts["timestamp"] + counts["request_id"] + counts["both"]:
        return None
    return {"shown": len(rows), "http_500": actual, "would_remove": sum(counts.values()), **counts}


def inspect(record, trace):
    if (
        not isinstance(record, dict)
        or record.get("record_only")
        or not isinstance(trace, dict)
        or trace.get("state") not in ("review", "no_flags", "abstain")
    ):
        return None
    args = {}
    events = observation_events(record, log_args=args)
    shown = trace.get("events")
    if not events or not isinstance(shown, list) or len(events) != len(shown):
        return None
    pages = []
    for event, body, _ in visible_log_pages(record, events, ("frontend",)):
        call = event["call"]
        if event != shown[call - 1]:
            return None
        if not _current_app(args[call]) or not (counts := _scan(body, args[call])):
            continue
        pages.append({"call": call, "turn": event["turn"], "visible_from": event["visible_from"], **counts})
    if not pages:
        return None
    return {"version": 1, "pages": sorted(pages, key=lambda p: (p["visible_from"], p["call"]))}


def markdown(view):
    if not view:
        return ""
    lines = [
        "## 检索 500 时命中了哪些字段",
        "",
        "原查询把 500 当作任意位置的数字。下表只检查实际显示的前端日志行，不包含省略的日志。",
        "",
        "| 调用 | 可见轮次 | 显示行 | 可解析的 500 完成行 | 仅时间戳 | 仅请求标识 | 两者都有 | 仅耗时 | 其余可能丢失 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for p in view["pages"]:
        lines.append(
            f"| #{p['call']} | {p['visible_from']} | {p['shown']} | {p['http_500']} | {p['timestamp']} | "
            f"{p['request_id']} | {p['both']} | {p['duration']} | {p['unclassified']} |"
        )
    lines.extend(
        [
            "",
            (
                f"如果要找前端 HTTP 500，保留其他关键词，仅将独立的 500 分支改为 `{STATUS_PATTERN}`，"
                "并核对完成记录顶层的状态字段。后五列是将新条件套到已见行时会排除的内容，互不重叠。"
            ),
            "",
            (
                "查询正文中的上游错误或耗时需要保留相应的文本条件。嵌套字段也能匹配正则。"
                "没有重发请求，无法知道省略的行中会找回多少条，不能用这些数字推断错误率。"
            ),
        ]
    )
    return "\n".join(lines) + "\n"
