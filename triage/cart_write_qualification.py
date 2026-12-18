"""Preview a narrowly scoped qualification, never submit it as an answer."""

from __future__ import annotations

import re
from copy import deepcopy
from unicodedata import category, normalize

from triage import (
    cart_claim,
    cart_scope,
    cart_write_timing,
    decision_context,
    decision_text,
    dispatch_review,
    holmes_io,
)

_LEAD = re.compile(r"(?:(?:cartservice|购物车(?:服务)?)(?:的|[：:])?[ \t]*)?", re.IGNORECASE)
_SUBJECT = re.compile(
    r"每一?[个次](?:购物车(?:服务)?)?[ \t]*(?:g?RPC[ \t]*)?(?:调用|请求|方法|操作)?[ \t]*[（(]",
    re.IGNORECASE,
)
_STEP = re.compile(
    r"[ \t]*(?:均|都|各)?(?:稳定)?(?:多出|增加)(?:了)?[ \t]*(?:约|大约)?[ \t]*"
    r"(?P<amount>(?P<low>[1-9][0-9]{0,4})[ \t]*(?:[–—~～-]|到|至)[ \t]*"
    r"(?P<high>[1-9][0-9]{0,4})[ \t]*(?:ms|毫秒))(?=$|[；;。])",
    re.IGNORECASE,
)
_WRITE = re.compile(r"加购|AddItem(?:Async)?|POST/cart(?!/checkout)", re.IGNORECASE)
# The detector can flag a broad list for a human. For a text edit the list
# must be closed and must not describe a method as both a read and a write.
_METHOD = re.compile(
    r"(?:也|还)?(?:包括|包含|含)?\s*(GetCart|EmptyCart|AddItem)(?:Async)?"
    r"(?:\s*(?:在内|路径|操作|调用|请求|方法))?",
    re.IGNORECASE,
)
_ATTRIBUTED = re.compile(
    r"原话|(?:以下|上述|告警|工单|用户|报告|引述|引用|见|附|根据|来自|为|是)(?:的)?原文|原句|引用|转述|引述|摘自|摘录|照录|复述|引自|初判|传言|"
    r"被否定|被推翻|并非事实|说法是错|不代表本次|撤回此|仅供讨论|"
    r"verbatim|quotedfrom|directquote|retracted|disproved",
    re.IGNORECASE,
)
_REFERENCE = re.compile(
    r"这[一项条种个]|[上前][一述面项文]|该[说项结推]|本[条项次]|购物车|cart|逐次|每[次个]|所有|写入",
    re.IGNORECASE,
)
_LIMITED = re.compile(
    r"证伪|仅|只|除外|排除|例外|适用|限于|其余|以上|上[一述项]|这[种一]|该[结说]|"
    r"不含|而非|实际|但是|[；;。]但|假设|推测|存疑|错误|未测|写操作|写入|读请求|仍需核实"
)
_EACH = re.compile(
    r"(?:每[个次笔种]|每一[个次笔种]|各个|全部|所有).{0,24}(?:调用|操作|请求|方法|RPC|GetCart|EmptyCart)",
    re.IGNORECASE,
)
_FIXED = frozenset(
    {"object", "cause", "evidence", "explains", "why", "alternatives", "explanation", "unexplained"}
)


def _compact(text):
    # This is for matching only. Never normalize the text that will be shown.
    return "".join(ch for ch in normalize("NFKC", text) if not ch.isspace() and category(ch) != "Cf")


def _key(key):
    compact = _compact(key)
    if _WRITE.search(compact) or _ATTRIBUTED.search(compact):
        raise ValueError("ambiguous key outside the selected claim")


def _draft(text):
    # Keep the number only as a hypothesis. Do not assert that either
    # remaining method was individually timed, or change a different claim.
    if not isinstance(text, str) or len(text) > 4096 or "\n" in text or "\r" in text:
        return None
    prefix = _LEAD.match(text)
    group = cart_scope._GROUP.match(text, prefix.end())
    if not group or not _SUBJECT.match(group[0]) or not (step := _STEP.match(text, group.end())):
        return None
    methods = re.split(r"[,，、/]", group[1] or group[2])
    tokens = {m[1].lower() for part in methods if (m := _METHOD.fullmatch(part.strip()))}
    if len(methods) != 3 or tokens != {"getcart", "emptycart", "additem"}:
        return None
    lo, hi = step["low"], step["high"]
    if not 0 < int(lo) < int(hi) <= 60_000:
        return None
    tail = text[step.end() :]
    if _LIMITED.search(_compact(tail)):
        return None
    replacement = (
        f"每次多出约 {step['amount']} 是待核假设。GetCart、EmptyCart 的逐次耗时仍需核对。"
        "现有日志能看到 AddItem 入口，无法确定加购耗时增量"
    )
    return (text[: prefix.end()] + replacement + tail, tail, (lo, hi))


def _disputed(text, numbers):
    # Evidence can explicitly disprove an alternative. Do not bind that
    # statement to this timing claim across a line or a sentence boundary.
    for line in re.split(r"[；;。\n\r]", text):
        part = _compact(line)
        if "证伪" in part and (_REFERENCE.search(part) or any(n in part for n in numbers)):
            return True
    return False


def _mentions(value, numbers):
    if isinstance(value, str):
        compact = _compact(value)
        if _ATTRIBUTED.search(compact) or ("证伪" in compact and _disputed(value, numbers)):
            raise ValueError("attributed or withdrawn statement")
        if _WRITE.search(compact):
            yield "write"
        if _EACH.search(compact):
            yield "per_call"
        if all(re.search(r"(?<![0-9])" + n + r"(?![0-9])", compact) for n in numbers):
            yield "numbers"
    elif isinstance(value, list):
        for part in value:
            yield from _mentions(part, numbers)
    elif isinstance(value, dict):
        for key, part in value.items():
            _key(key)
            yield from _mentions(part, numbers)


def _related(pending, report, index, tail, numbers):
    # A mention may be a question, an alternative, or a denial. No raw key,
    # string value, model metadata or copied fragment enters the summary.
    found = {}

    def add(location, value):
        if kinds := set(_mentions(value, numbers)):
            found.setdefault(location, set()).update(kinds)

    preamble = decision_context._preamble(pending["content"])
    if "write" in set(_mentions(preamble, numbers)):
        raise ValueError("write mentioned outside the selected field")
    for line_no, text in enumerate(preamble.splitlines(), 1):
        add(f"preamble.{line_no}", text)
    for section, values in report.items():
        _key(section)
        if section not in ("root_causes", "not_causes"):
            add(section if section in _FIXED else "other", values)
            continue
        for i, item in enumerate(values):
            for key, value in item.items():
                _key(key)
                if section == "root_causes" and i == index and key == "cause":
                    add(f"{section}.{i}.cause.tail", tail)
                else:
                    add(f"{section}.{i}." + (key if key in _FIXED else "other"), value)
    if len(found) > 48:
        raise ValueError("too many related passages")
    return [{"location": place, "markers": sorted(kinds)} for place, kinds in found.items()]


def preview(history, pending):
    """Return non-executable text privately, with fixed public coordinates and review markers."""
    try:
        note = cart_write_timing.review(history, pending)
        if not note or note["form"] != "group":
            return None
        original = cart_claim._report(pending)
        index = int(note["field"].split(".")[1])
        source = original["root_causes"][index]["cause"]
        if not (edit := _draft(source)):
            return None
        new, tail, numbers = edit
        related = _related(pending, original, index, tail, numbers)
        if any("write" in row["markers"] for row in related):
            return None
        revised = deepcopy(original)
        revised["root_causes"][index]["cause"] = new
        candidate, span = decision_text._change(
            pending["content"], original, revised, index, field_name="cause"
        )
        changed = {"role": "assistant", "content": candidate}
        decoded = cart_claim._report(changed)
        if not holmes_io._same_json(decoded, revised) or cart_write_timing.review(history, changed):
            return None
        decoded["root_causes"][index]["cause"] = source
        if not holmes_io._same_json(decoded, original):
            return None
        return decision_text.TextPreview(
            {
                "version": 1,
                "state": "review_only",
                "field": note["field"],
                "turn": note["turn"],
                "span": span,
                "related": related,
            },
            candidate,
        )
    except dispatch_review._INVALID:
        return None
