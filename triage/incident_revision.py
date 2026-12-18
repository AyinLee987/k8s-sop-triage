"""A private, optional second opinion about one separately explained checkout failure.

The reviewer picks a classification, never returns a replacement diagnosis.
Only a detached V4 proposal is produced. The original report, provider message,
preamble and any subsequent actions remain under the caller's control.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass, field
from unicodedata import normalize

from triage import (
    cart_claim,
    cart_request_review,
    decision_context,
    dispatch_review,
    holmes_io,
    incident_scope,
    tool_coach,
    trajectory,
)
from triage import visible_failures as vf
from triage.redecision import digest, require

_LIMIT = 12 * 1024
_FIELDS = {
    "object",
    "role",
    "cause",
    "mechanism",
    "confidence",
    "evidence",
    "explains",
    "alternatives",
}
_RELATED = re.compile(
    r"拒卡|拒收|拒付|拒绝.{0,6}卡|卡.{0,8}被拒|不支持.{0,5}卡|visa[_ -]?electron|card.declin",
    re.IGNORECASE,
)
_SHARED = re.compile(
    r"排队|共享|锁竞争|占用|阻塞|队列|重试|耗尽|饱和|拥塞|挤占|背压|"
    r"queue|contention|saturat|backpressure|head.of.line|shared.pool|blocking|retr(?:y|ies)",
    re.IGNORECASE,
)
_LINK = re.compile(
    r"root_?causes?|secondary|次因|次要(?:根因|原因)|另[一1](?:个|项)?(?:原因|根因)|"
    r"[二两三四五六七八九十2-9](?:条|项|个|大|种)?(?:原因|根因)|"
    r"第[一二两三四五六七八九十0-9]+(?:条|项|个|因)|(?:根因|原因|见|参照|依赖)[#一二三0-9]",
    re.IGNORECASE,
)
_QUALIFIER = re.compile(r"与延迟无关(?=[）)]?[。.]?\s*$)")
_REFUSAL_END = re.compile(
    r"(?<!\d)500\s*[（(](?:占比\s*[<>]?\s*\d+(?:\.\d+)?[%％][，,]\s*)?与延迟无关[）)]$"
)


@dataclass(frozen=True, slots=True)
class Proposal:
    """Never render raw private content implicitly. This is not a sendable message."""

    summary: dict
    report: dict = field(repr=False)
    separated: dict = field(repr=False)


def _elapsed(history, source):
    # A completion has to be on the exact same page and request as the
    # selected error. Never borrow elapsed time from another sample.
    arrivals = tool_coach._arrivals(history, latest_only=False)
    pages, facts, conflicts = cart_request_review._read_pages(arrivals)
    require(not conflicts)
    matches = [
        vf.completion(facts[key, vf._DONE])
        for pos, page, _ in pages
        if pos["issued"] == source["issued"]
        for key, lines in page.items()
        if lines.get(vf._ERROR) == source["error_line"]
        and [lines.get(vf._DONE)] == source["completion_lines"]
    ]
    require(len(matches) == 1)
    done = matches[0]
    require((done.method, done.path, done.status) == ("POST", "/cart/checkout", 500))
    return done.took_ms


def _compact(value):
    if type(value) is dict:
        return _compact(list(value.values()))
    if type(value) is list:
        return "|".join(_compact(item) for item in value)
    return "".join(normalize("NFKC", str(value)).split())


def _independent(block, revised, target):
    # A cause may refer to its sibling by event or ordinal, without naming
    # the service. Walk decoded values so escaped keys do not mask a link.
    retained = _compact(revised)
    preamble = decision_context._preamble(block["content"])
    require(not _LINK.search(retained))
    primary = _compact(revised["root_causes"])
    require(not _RELATED.search(primary) and "paymentservice" not in primary.lower())
    # A non-cause may cite the same refusal as evidence for a different
    # service being healthy. Keep that observation, never erase it.
    require(not _RELATED.search(_compact(revised["unexplained"])))
    require(
        all(
            "paymentservice" not in trajectory.services(row["object"])
            for row in revised["not_causes"]
        )
    )
    require(not _SHARED.search(_compact([revised, target])))
    require(not re.search(r"限流|拖累", _compact([target, revised["explanation"]])))
    # Compare rows of a service inventory independently. Other prose may
    # wrap across several lines and is checked as a complete paragraph.
    for paragraph in re.split(r"\r?\n(?:[ \t]*\r?\n|(?=[ \t]*\|))", preamble):
        text = _compact(paragraph)
        if _RELATED.search(text) or "paymentservice" in text.lower():
            require(not _SHARED.search(text) and not re.search(r"限流|拖累", text))


def _explanation(text, elapsed):
    require(type(text) is str and text.strip())
    markers = decision_context._markers(text)
    if markers:
        # Do not remove a general statement about the primary, even if the
        # same report mentions a refusal. Restrict this to a trailing clause.
        clauses = re.split(r"[；;。\n]", text.strip().rstrip("。"))
        last = clauses[-1]
        require(
            markers == ["no_effect"]
            and len(last) < 180
            and not _RELATED.search(_compact(clauses[:-1]))
            and _RELATED.search(last)
            and not re.search(
                r"监控|摘要|同一|同笔|根因|并非|不是|未发生|未拒|排除", _compact(last)
            )
            and _REFUSAL_END.search(last)
            and trajectory.services(last) in ([], ["paymentservice"])
            and text.count("与延迟无关") == 1
            and _QUALIFIER.search(last)
            and not decision_context._markers(_QUALIFIER.sub("", text))
        )
        text = _QUALIFIER.sub("拒卡对延迟的影响尚未量化", text)
    else:
        # Unfamiliar references might assert a specific monitoring match
        # or make the refusal part of a compound cause. Leave those alone.
        require(not _RELATED.search(_compact(text)))
        require(not re.search(r"500|paymentservice|下单失败", text, re.IGNORECASE))
    lead = text.rstrip()
    return (
        lead
        + ("" if lead.endswith(("。", ".")) else "。")
        + (
            f"前端日志显示一笔下单因卡种拒收返回 HTTP 500，整笔耗时 {elapsed:g} 毫秒。"
            "不能把整笔耗时归给拒卡，也未核实它与监控摘要中的拒卡是否为同一笔。"
            "对其他慢请求的影响仍需独立证据。"
        )
    )


def _prepare(history, pending, prompt, compacted):
    require(compacted is False and type(history) in (tuple, list))
    snapshot = deepcopy([*history, pending])
    require(holmes_io._same_json(snapshot, [*history, pending]))
    history, pending = snapshot[:-1], snapshot[-1]
    block, check = decision_context._prepare(history, pending, prompt)
    require(check and check.summary["kind"] in ("card", "card_counts"))
    note = incident_scope.review(history)
    require(note and note["through_turn"] + 1 == check.summary["turn"])
    source = note["source"]
    require(
        all(
            check.summary[k] == source[k]
            for k in ("issued", "returned", "visible_from")
        )
    )
    index = int(check.summary["field"].split(".")[1])
    report = cart_claim._report(block)
    require(
        report.keys() == {"root_causes", "not_causes", "unexplained", "explanation"}
    )
    require(type(report["not_causes"]) is list and type(report["unexplained"]) is list)
    require(all(type(row) is str for row in report["unexplained"]))
    require(
        all(
            type(row) is dict
            and row.keys() <= {"object", "why"}
            and row["object"].strip()
            and all(type(v) is str for v in row.values())
            for row in report["not_causes"]
        )
    )
    for item in report["root_causes"]:
        require(item.keys() <= _FIELDS)
        require(
            all(
                type(item[k]) is str for k in item.keys() - {"evidence", "alternatives"}
            )
        )
        require(type(item.get("evidence", [])) is list)
        require(all(type(row) is str for row in item.get("evidence", [])))
        require(type(item.get("alternatives", [])) is list)
    revised = deepcopy(report)
    target = revised["root_causes"].pop(index)
    require(
        target["role"] == "secondary"
        and trajectory.services(target["object"]) == ["paymentservice"]
        and target.get("mechanism") == "app"
        and not target.get("alternatives")
        and _RELATED.search(target["cause"])
    )
    primaries = revised["root_causes"]
    require(
        primaries
        and all(
            item["role"] == "primary"
            and item["cause"].strip()
            and trajectory.services(item["object"])
            and "paymentservice" not in trajectory.services(item["object"])
            for item in primaries
        )
    )
    _independent(block, revised, target)
    elapsed = _elapsed(history, source)
    revised["explanation"] = _explanation(report["explanation"], elapsed)
    decoded = trajectory.parse_report(
        {"result": json.dumps(revised, ensure_ascii=False, allow_nan=False)}
    )
    require(holmes_io._same_json(revised, decoded))
    packet = {
        "version": 1,
        "question": (
            "用户主诉变慢且没有报错。只判断这条次因是否有依据列为主诉的独立根因。"
            "keep 保留，separate 作为单笔失败单独解释，uncertain 暂不决定。"
            "原答中的断言需核对。选项并不授权修改主因或执行任何操作。"
        ),
        "measurement": note["measurement"],
        "frontend": {
            "source": source,
            "request_ms": elapsed,
            "observation": "同一请求出现卡种拒收和下单 500。与摘要的逐笔对应关系未知。",
        },
        "primary": [{k: p[k] for k in ("object", "cause")} for p in primaries],
        "secondary": target,
        "explanation": report["explanation"],
        "if_separate": revised["explanation"],
    }
    packet["binding"] = digest([prompt, snapshot, packet])
    require(len(encode(packet)) <= _LIMIT)
    brief = {
        "version": 1,
        "state": "review_only",
        "turn": check.summary["turn"],
        "secondary_index": index,
        "preserved_primary": len(primaries),
        "has_preamble": bool(decision_context._preamble(block["content"]).strip()),
    }
    return packet, Proposal(brief, revised, target)


def encode(packet):
    return json.dumps(
        packet,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf8")


def prepare(history, pending, *, prompt, compacted):
    """Give only this private, size-limited packet to the local second reader."""
    try:
        return _prepare(history, pending, prompt, compacted)[0]
    except dispatch_review._INVALID:
        return None


def preview(history, pending, response, *, prompt, compacted):
    """Recheck all evidence and the precise pending answer before using a choice."""
    try:
        packet, proposal = _prepare(history, pending, prompt, compacted)
        require(
            holmes_io._same_json(
                response, {"binding": packet["binding"], "choice": "separate"}
            )
        )
        return proposal
    except dispatch_review._INVALID:
        return None
