"""Offline, page-specific questions about counts in an unsigned handoff.

No assessment of the incident, response update, automatic retry or alert delivery.
The only inputs are the messages preceding a pending answer and the answer itself.
"""

import csv
import json
import re
import sys
from dataclasses import dataclass

from scripts import log_source_claims as source
from scripts import request_lookup_demand as logs
from scripts import window_count_math as checks
from triage import holmes_io, log_pages, log_preview, log_stages, tool_evidence
from triage.boutique import SERVICES
from triage.log_time import NS

_COUNT = re.compile(
    r"(?<![0-9.,])(?P<minutes>[1-9][0-9]{0,3})\s*分钟\s*(?:内)?"
    r"(?:\s*(?:的|共计|共|总计|合计|共有|仅有|只有|仅|日志|一共|为|有)){0,4}"
    r"\s*[*\x60]{0,2}(?P<number>[1-9]\d{0,2}(?:,\d{3}){1,3}|[1-9][0-9]{0,11})"
    r"[*\x60]{0,2}\s*(?P<unit>条|行)"
)
_SCOPE = re.compile(
    r"(?<![a-zA-Z0-9_-])(?P<service>"
    + "|".join(sorted(SERVICES, key=len, reverse=True))
    + r")(?P<suffix>-[a-z0-9]{8,10}-[a-z0-9]{5})?(?![a-zA-Z0-9_-])"
)
_UNSAFE = re.compile(
    r"可能|估计|估算|大致|大概|疑似|怀疑|约|至少|至多|近似|不到|超过|不少于|不超过|"
    r"低于|高于|少于|多于|左右|以上|以下|余条|余行|筛[选除]?前|原始|过滤前|窗口外|"
    r"展示|显示|匹配|抽样|样本|上限|下限|返回了|返回共|合并|累计|多次查询|全部副本|"
    r"多个|跨|上次|上一|前一|据称|声称|有人|旧稿|报告称|原文|引用|转述|"
    r"撤回|写错|更正|订正|纠正|改为|错误地|误以为|误写|不是|并非|不应|不能|不对|不成立|实际|"
    r"如果|假如|假设|例如|例子|示例|是否|未确认|待核|？|\?|[≈<>≤≥~～]|"
    r"\d{1,2}:\d{2}|[“”‘’「」]|[0-9]+[smh]\s*(?:内|以来)"
)
_JSON = re.compile(r'\{\s*"object"\s*:')
_FIELDS = (
    "case",
    "turn",
    "arm",
    "call",
    "sent",
    "visible",
    "service",
    "seconds",
    "clock",
    "total",
    "removed",
    "max_in_window",
    "line",
    "from",
    "to",
    "claimed",
)


@dataclass(frozen=True)
class Page:
    index: int
    sent: int
    visible: int
    service: str
    pod: str
    seconds: int | None
    clock: int
    total: int
    matched: int
    removed: int
    multiple: bool

    @property
    def high(self):
        return self.total - self.removed


@dataclass(frozen=True)
class Claim:
    service: str
    pod: str | None
    seconds: int
    value: int
    line: int
    left: int
    right: int


def span(p):
    start = p.get("start_time")
    if (
        isinstance(start, str)
        and re.fullmatch(r"-[1-9][0-9]{0,4}", start)
        and not p.get("end_time")
    ):
        return -int(start)
    return None


def inspect_page(call, reply, index, turn, visible):
    record = logs.read(call, reply)
    if not record:
        return None
    p, page, _ = record
    removed, _, _ = checks.range_counts(page)
    seconds = span(p)
    clock = 0
    if seconds:
        _, footer = log_preview.split_output(reply["content"].replace("\r\n", "\n"))
        interval = log_pages._time_bounds(p, footer, require_closed=True)
        if not interval or interval[1] - interval[0] != seconds * NS:
            return None
        clock = interval[1] // NS
    return Page(
        index,
        turn,
        visible,
        log_stages._request_service(p),
        p["pod_name"],
        seconds,
        clock,
        page["total"],
        page["matched"],
        removed,
        page["multiple_containers"],
    )


def pages(history):
    turns = sum(m["role"] == "assistant" for m in history)
    calls = [
        c
        for m in history
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or []
    ]
    replies = {m["tool_call_id"]: m for m in history if m["role"] == "tool"}
    states = iter(source.receipts(history))
    verified = []
    blocked = set()
    for i, c in enumerate(calls, 1):
        if c["function"]["name"] != source.LOG:
            continue
        turn, visible, code = next(states)
        reply = replies.get(c["id"])
        if code == "equal" and turn < visible <= turns + 1:
            item = inspect_page(c, reply, i, turn, visible)
            if item:
                verified.append(item)
                continue
        # An explicit failure without a data page cannot supply a competing count.
        if reply and isinstance(reply.get("content"), str):
            problem, raw = tool_evidence.unpack(
                reply["content"], {}, c["id"], source.LOG
            )
            if not problem and re.fullmatch(
                r"Tool call failed: [^\r\n]{1,512}\s*", raw
            ):
                continue
        try:
            args = holmes_io.parse_object(c["function"]["arguments"])
            p = log_stages.log_parameters(args)
            svc = log_stages._request_service(p)
        except (ValueError, RecursionError):
            svc = None
        if not svc:
            blocked.add((None, None))
        else:
            blocked.add((svc, span(p)))
    return verified, blocked


def units(line):
    # Never carry the subject from one JSON object into the next one.
    if _JSON.search(line):
        decoder = json.JSONDecoder()
        for mark in _JSON.finditer(line):
            try:
                _, end = decoder.raw_decode(line, mark.start())
                record = line[mark.start() : end]
                obj = holmes_io.parse_object(record)
            except (ValueError, RecursionError):
                continue
            if set(obj) == {"object", "why"} and all(
                isinstance(v, str) for v in obj.values()
            ):
                yield mark.start(), record
        return
    if '"' not in line and not line.strip().startswith((">", "#", "~~~")):
        yield 0, line


def claims(text):
    if re.search(r"勘误|撤回|更正|订正|说法有误", text):
        return
    for line_no, line in enumerate(text.splitlines(), 1):
        if len(line) > 32768:
            continue
        for base, segment in units(line):
            if _UNSAFE.search(segment) or len(segment) > 480:
                continue
            candidates = list(_COUNT.finditer(segment))
            sources = list(_SCOPE.finditer(segment))
            if len(candidates) != 1 or len({m["service"] for m in sources}) != 1:
                continue
            match = candidates[0]
            pods = {m[0] for m in sources if m["suffix"]}
            if (
                len(pods) > 1
                or sources[0].start() > match.start()
                or match.start() - sources[0].start() > 180
            ):
                continue
            tail = segment[match.end() :].lstrip("* \x60")
            if not (
                tail.startswith(("日志", "启动日志"))
                or (
                    "日志" in segment[: match.start()]
                    and (not tail or tail[0] in "，。；）)、|,.) ")
                )
            ):
                continue
            yield Claim(
                sources[0]["service"],
                next(iter(pods), None),
                int(match["minutes"]) * 60,
                int(match["number"].replace(",", "")),
                line_no,
                base + match.start(),
                base + match.end(),
            )


def bind(claim, verified, blocked):
    if {(None, None), (claim.service, None), (claim.service, claim.seconds)} & blocked:
        return None
    choices = [
        p for p in verified if p.service == claim.service and p.seconds == claim.seconds
    ]
    if len({p.pod for p in choices}) != 1 or any(
        p.multiple or p.high >= claim.value or (claim.pod and claim.pod != p.pod)
        for p in choices
    ):
        return None
    same = [p for p in choices if p.total == claim.value]
    return same[0] if len(same) == 1 else None


def preview(history, text):
    verified, blocked = pages(history)
    matches = checks.numbers(text) - {0}
    a = [p for p in verified if p.removed]
    b = [p for p in a if {p.total, p.matched} & matches]
    selected = {}
    for ref in claims(text):
        page = bind(ref, verified, blocked)
        if page is not None:
            selected.setdefault(page, ref)
    return {"A": dict.fromkeys(a), "B": dict.fromkeys(b), "C": selected}


def emit():
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(_FIELDS)
    for case, h, _ in sorted(source.ordered()):
        if h[-1]["role"] != "assistant" or h[-1].get("tool_calls"):
            raise ValueError("not a pending final answer")
        turn = sum(m["role"] == "assistant" for m in h)
        for arm, items in preview(h[:-1], h[-1]["content"]).items():
            for p, ref in items.items():
                tail = (
                    ("", "", "", "")
                    if ref is None
                    else (ref.line, ref.left, ref.right, ref.value)
                )
                w.writerow(
                    [
                        case,
                        turn,
                        arm,
                        p.index,
                        p.sent,
                        p.visible,
                        p.service,
                        p.seconds,
                        p.clock or "",
                        p.total,
                        p.removed,
                        p.high,
                        *tail,
                    ]
                )


if __name__ == "__main__":
    emit()
