"""Ask about a specific recommendation premise in an unsigned final answer.

The comparison is advisory. Do not modify the answer, move an excluded service
to the cause list or infer a transaction from the timing comparison.
"""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    catalog_coach,
    catalog_scope,
    claim_subject,
    recommendation_match,
    trajectory,
)

_REC = catalog_scope._REC
_RETRACTION = re.compile(
    r"撤回|错误|纠正|有误|不能这么说|无此依据|没有依据|并非|更正|不成立|不正确|不对|反例|旧说|"
    r"误以为|误解|不应|否认|假设|仅为示例|引用|前文所述|此前认为|说法不|误区|不是|说反|原说|"
    r"若|假如|实际由|实际上由|实为|上(?:述|面)(?:是|的)?(?:误|错)|[“”「」『』]"
)
_QUOTED = re.compile(r"^\s*(?:>|[‘'\"＂]|~{2})|(?:^|[。！？])\s*(?:原文|引文|例子|误判|旧结论)")


def _related(report, pod):
    hits = []
    for section in ("root_causes", "not_causes"):
        for i, item in enumerate(report.get(section, ())):
            name = item["object"]
            if trajectory.services(name) == [_REC]:
                hits.append((f"{section}.{i}", name))
    if len(hits) != 1:
        return None
    field, name = hits[0]
    direct = name == "boutique/pod/" + pod
    if not direct and claim_subject.resolution(name, {pod}) not in ("literal", "qualified", "queried_pod"):
        return None
    named = re.findall(r"(?<![a-z0-9-])recommendationservice-[a-z0-9]+-[a-z0-9]+(?![a-z0-9-])", name)
    if set(named) - {pod}:
        return None
    return field, bool(named)


def _assertions(report):
    for i, text in enumerate(report.get("unexplained", ())):
        yield f"unexplained.{i}", text
    for section, key in (("root_causes", "cause"), ("not_causes", "why")):
        for i, item in enumerate(report.get(section, ())):
            yield f"{section}.{i}.{key}", item.get(key)


def _premise(report, content):
    hits = []
    for field, text in _assertions(report):
        if not isinstance(text, str):
            continue
        value = text.strip()
        match = catalog_scope._ATTRIBUTION.match(value) or catalog_scope._DIRECT.fullmatch(value)
        if not match:
            continue
        if (
            len(value) > 400
            or not value.isprintable()
            or _RETRACTION.search(value)
            or (value[match.end() :] and value[match.end()] not in "，,、?？。；;（(")
        ):
            return None
        hits.append({"kind": "caller", "field": field, "items": int(match[1])})
    if line := recommendation_match.claim_line(content):
        rows = content.splitlines()
        row = rows[line - 1]
        if (
            len(row) > 512
            or _QUOTED.search(row)
            or _RETRACTION.search(row)
            or re.search(r"没说|不认为|不可|不能|说过|原先|推翻|质疑|反驳|曾以为|未必|猜测", row)
            or any(_RETRACTION.search(x) or _QUOTED.search(x) for x in rows[max(0, line - 2) : line + 1])
        ):
            return None
        hits.append({"kind": "product_route", "field": "preamble", "line": line})
    return hits[0] if len(hits) == 1 else None


def _source(claim, related, named, table, pages):
    if claim["kind"] == "product_route":
        if not related.startswith("not_causes."):
            return None
        return catalog_coach._route(table, pages)
    if not named or (
        not claim["field"].startswith("unexplained.") and not claim["field"].startswith(related + ".")
    ):
        return None
    for ref, rows in pages[_REC]:
        if all(len(ids) == claim["items"] for _, ids in rows):
            return {"lists": ref, "visible_from": max(table["visible_from"], ref["visible_from"])}
    return None


def _standalone(report, owner):
    # The optional trajectory check has no action to advise on. An ambiguous
    # mention must not be treated as a missing target, including mixed lists.
    objects = [item["object"] for key in ("root_causes", "not_causes") for item in report.get(key, ())]
    mentions = [v for v in objects if re.search(r"recommend|推荐", v, re.IGNORECASE)]
    if len(mentions) != int(bool(owner)):
        return False
    return not any(
        isinstance(text, str) and re.search(r"撤回|说反|更正|推翻|误以为|前述.{0,8}不成立", text)
        for _, text in _assertions(report)
    )


def review(messages, pending, *, standalone_route=False):
    """Only trajectory review may flag an isolated product-page inference.

    The default advice and preview contract still requires a related service action.
    """
    try:
        if not (report := cart_claim._report(pending)) or len(pending["content"]) > 131072:
            return None
        if not (claim := _premise(report, pending["content"])):
            return None
        if not (evidence := catalog_coach._evidence(messages)):
            return None
        turn, pods, table, pages = evidence
        owner = _related(report, pods[_REC])
        if (
            standalone_route
            and claim["kind"] == "product_route"
            and (not owner or not owner[0].startswith("not_causes."))
        ):
            if not _standalone(report, owner):
                return None
            field = None
            source = catalog_coach._route(table, pages)
        elif owner:
            field, named = owner
            source = _source(claim, field, named, table, pages)
        else:
            return None
        if not source:
            return None
        return {
            "version": 1,
            "turn": turn,
            "related": field,
            **claim,
            "image": table,
            "tag": catalog_scope._VERSION,
            **source,
        }
    except catalog_coach._INVALID:
        return None


def _location(ref):
    return f"（调用 {ref['issued']}，回包 {ref['returned']}）"


def describe(note):
    if not note:
        return ""
    version = f"若镜像表{_location(note['image'])}所示版本与 {catalog_scope._VERSION} 源码一致，"
    rec = _location(note["lists"])
    if note["kind"] == "caller":
        return (
            f"请核对 {note['field']} 中逐件查详情的调用方，并复查 {note['related']}。"
            f"{version}推荐服务查 ListProducts，frontend 收到推荐编号后才逐件查 GetProduct。"
            f"推荐日志{rec}每条显示 {note['items']} 个编号，不能据此确认 RPC 次数或拆分耗时。"
        )
    follow = (
        f"，并复查 {note['related']}。" if note["related"] else "。这条提示只涉及正文，不判断应否排除服务。"
    )
    return (
        f"请核对正文第 {note['line']} 行用单编号记录推断商品页调用频率的依据{follow}"
        f"{version}推荐日志{rec}打印的是返回列表。"
        f"按原时钟，前端日志{_location(note['frontend'])}中有 {note['interior']} 笔区间内的商品页请求"
        "可以各配一条相容记录。时间相容不能确认调用关系或频率，也无法直接推断根因。"
    )
