"""Preview a narrowly scoped qualification, never submit it as an answer."""

from __future__ import annotations

import re
from copy import deepcopy
from unicodedata import normalize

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
_EACH = re.compile(
    r"(?:每[个次笔种]|每一[个次笔种]|各个|全部|所有).{0,24}(?:调用|操作|请求|方法|RPC|GetCart|EmptyCart)",
    re.IGNORECASE,
)
_FIXED = frozenset(
    {"object", "cause", "evidence", "explains", "why", "alternatives", "explanation", "unexplained"}
)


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
    if len(methods) != 3 or not all(cart_scope._MEMBER.fullmatch(k.strip()) for k in methods):
        return None
    tokens = {m.lower() for m in re.findall(r"GetCart|EmptyCart|AddItem", group[0], re.IGNORECASE)}
    if tokens != {"getcart", "emptycart", "additem"}:
        return None
    lo, hi = step["low"], step["high"]
    if not 0 < int(lo) < int(hi) <= 60_000:
        return None
    tail = text[step.end() :]
    if _WRITE.search("".join(tail.split())):
        return None
    replacement = (
        f"每次多出约 {step['amount']} 是待核假设。GetCart、EmptyCart 的逐次耗时仍需核对。"
        "现有日志能看到 AddItem 入口，无法确定加购耗时增量"
    )
    return (text[: prefix.end()] + replacement + tail, tail, (lo, hi))


def _mentions(value, numbers):
    if isinstance(value, str):
        compact = "".join(normalize("NFKC", value).split())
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
        for part in value.values():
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
        if section not in ("root_causes", "not_causes"):
            add(section if section in _FIXED else "other", values)
            continue
        for i, item in enumerate(values):
            for key, value in item.items():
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
