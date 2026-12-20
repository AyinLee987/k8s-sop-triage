"""Check visible prose that converts CFS period counts into a latency bound.

A note connects one explicit calculation to one observed Pod row. It never
turns prose around a nonfinal diagnosis into an accepted structured answer.
"""

from __future__ import annotations

import re
from unicodedata import normalize

from triage import trajectory
from triage.boutique import SERVICES

TITLE = "限流周期占比能否约束单次请求的耗时"
ADVICE = "按请求对齐调用链、排队和调度等待，不能把剩余时间直接归给下游。"

# A fraction, window and explicit wall-time bound must be in the same statement.
# Do not flag a table cell, a percentage alone, or an independent duration.
_CLAIM = re.compile(
    r"(?<![a-z0-9_-])(?P<name>前端|" + "|".join(map(re.escape, sorted(SERVICES))) + r")"
    r"(?:在|最近|的)?(?P<window>[1-9][0-9]{0,4})(?:s|秒)窗口(?:内|中)?"
    r"(?:的)?(?:cpu|cfs)?(?:被)?限流周期(?:占比)?(?:为|是|:)?"
    r"(?P<hit>[1-9][0-9]{0,11})/(?P<total>[1-9][0-9]{0,11})(?:=|约为|约|≈)"
    r"(?P<pct>[0-9]{1,2})%[,;]?(?:即|因此|所以|可见|意味着|说明|→|->)"
    r"(?P=name)?(?:最多|至多|上限)(?:只能|只会|只)?(?:损失|占用|占|为)?(?:约|≈)?"
    r"(?P=pct)%的?(?:墙上时间|墙钟时间|实际耗时|请求耗时|响应时间)"
)
_DOUBT = re.compile(
    r"[?？]|假设|举例|例如|未必|不一定|不成立|不代表|不应|不能|无法|质疑|误以为|更正|撤回|错误"
)


def _claims(text):
    fenced = False
    for line, value in enumerate(text.splitlines(), 1):
        if value.lstrip().startswith(("\x60\x60\x60", "~~~")):
            fenced = not fenced
            continue
        if fenced or len(value) > 2048 or value.lstrip().startswith((">", "|", "{", "[")):
            continue
        compact = "".join(normalize("NFKC", value).lower().split()).replace("**", "")
        if _DOUBT.search(compact):
            continue
        for m in _CLAIM.finditer(compact):
            service = "frontend" if m["name"] == "前端" else m["name"]
            yield line, service, int(m["window"]), int(m["hit"]), int(m["total"]), int(m["pct"])


def inspect(raw, trace):
    text = raw.get("result", raw.get("analysis"))
    if not isinstance(text, str) or "限流" not in text or not trace.get("turns"):
        return None
    hits = list(_claims(text))
    if len(hits) != 1:
        return None
    line, service, window, hit, total, percent = hits[0]
    if hit >= total or percent != round(100 * hit / total):
        return None
    conflicts = {}
    waits = {}
    events = trajectory.observation_events(raw, conflicts=conflicts, metric_waits=waits)
    if not events:
        return None
    candidates = []
    for e in events:
        if e["tool"] != "boutique_pod_metrics":
            continue
        rows = [row for row in e.get("pod_cpu", ()) if row["service"] == service]
        matching = [row for row in rows if (row["throttled_periods"], row["periods"]) == (hit, total)]
        if matching:
            if len(rows) != 1:
                return None
            candidates.append(e)
    if len(candidates) != 1:
        return None
    event = candidates[0]
    # Old prose can be checked against the old label. Current waits are never
    # durations. Match only a globally unique set of counts, not an interval.
    if event["call"] not in waits and event.get("window_s") != window:
        return None
    # Review can annotate intervening log calls with follow-ups. Bind the metric itself.
    if (
        event not in trace.get("events", ())
        or event["call"] in conflicts
        or not event["visible_from"]
        or event["visible_from"] > trace["turns"]
    ):
        return None
    return {
        "service": service,
        "line": line,
        "answer_turn": trace["turns"],
        "call": event["call"],
        "visible_from": event["visible_from"],
        "window_s": window,
        "throttled_periods": hit,
        "periods": total,
        "percent": percent,
    }


def observation(note):
    return (
        f"{note['service']} 的限流周期数和总周期数与正文相同，"
        f"为 {note['throttled_periods']}/{note['periods']}，表格显示 {note['percent']}%。"
        f"正文引用了 {note['window_s']} 秒，仅核对了计数，实际采样时长须另核对端点。"
    )


def detail(note):
    return (
        f"第 {note['answer_turn']} 轮正文第 {note['line']} 行把周期占比用作耗时上限。"
        "表格没有逐周期的等待时长，也没有说明哪些周期与这次请求重叠。"
    )


def markdown(note):
    return (
        f"## {TITLE}\n\n第 {note['visible_from']} 轮可见的回包 #{note['call']} 显示，"
        f"{observation(note)}\n\n{detail(note)}{ADVICE}\n"
    )
