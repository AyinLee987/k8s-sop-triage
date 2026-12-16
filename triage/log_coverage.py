"""Local coverage check for broad clean-log statements in explicit exclusions.

The tool's display counters refer to lines from one query. Even a complete
page cannot establish the investigation window or whether a service was healthy.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

from triage import log_assertions, log_funnel, visible_claims, visible_failures
from triage.boutique import SERVICES
from triage.log_pages import _time_bounds, archived_output, validated_pages
from triage.trajectory import (
    _log_source,
    _normalize,
    object_services,
    parse_report,
    services,
)

_CLEAN = r"(?:无|没有|未见|未发现|没)\s*(?:明显)?(?:错误|异常|报错|errors?\b|warn(?:ing)?\b)"
_ASSERTION = re.compile(
    rf"(?:日志|logs?)(?:中|里)?[ ，,：:]*{_CLEAN}|{_CLEAN}\s*(?:日志|logs?)(?=\s*(?:$|[，、；。,.;]))",
    re.IGNORECASE | re.ASCII,
)
_CPU_SUFFIX = re.compile(
    r"[,，;；。]\s*不是\s*(?:自身|本身|本服务)\s*CPU(?:\s*(?:问题|导致|引起))?(?:\s*[.。])?\s*$",
    re.IGNORECASE,
)
_QUALIFIED = re.compile(
    r"""['"‘’“”「」『』`]|引用|引述|字样|说法|容器|container|server|proxy|"""
    r"[?？]|并非|不是|不代表|不能|不一定|无法|不足以|未必|尚未|假设|可能|难以|不确定|"
    r"不等于|不表示|误判|否认|所谓|待核|边车|sidecar|log-shipper|"
    r"可见|所见|所查|看过|看到|查到|返回的|显示的|截取|截断|省略|抽[样查]|样本|采样|片段|部分|有些|"
    r"筛选|过滤|尾部|最新|最近|仅|限于|本次查|查询结果|(?:[0-9一二三四五六七八九十百]{1,12}|若干|几)\s*(?:条|行|页)|"
    r"sampled|visible|returned|filtered|truncated|excerpt",
    re.IGNORECASE,
)


def _claim(item):
    why = item.get("why")
    if not isinstance(why, str) or log_assertions.looks_marked(why):
        return None
    # A separate closing denial of CPU causation does not negate a preceding
    # log statement. Keep all other qualifications across the entire reason.
    why = _CPU_SUFFIX.sub("", why)
    if _QUALIFIED.search(why) or not _ASSERTION.search(why):
        return None
    target = item["object"].strip().lower()
    names = object_services(target)
    if len(names) != 1:
        return None
    service = names[0]
    if service not in SERVICES or set(services(why)) - {service}:
        return None
    pod = rf"{re.escape(service)}(?:-[a-z0-9]+)+"
    named = set(re.findall(rf"(?<![a-z0-9-]){pod}(?![a-z0-9-])", why.lower()))
    note = rf"\s*(?:pod\s+)?({pod})\s*"
    if match := re.fullmatch(rf"(?:boutique/)?(?:pod/)?({pod})", target):
        named.add(match[1])
    elif match := re.fullmatch(
        rf"(?:boutique/)?(?:(?:service|deployment|statefulset)/)?{re.escape(service)}"
        rf"(?:\s*(?:（{note}）|\({note}\)))?",
        target,
    ):
        if replica := match[1] or match[2]:
            named.add(replica)
    else:
        return None
    return (service, next(iter(named), None)) if len(named) <= 1 else None


@dataclass(repr=False)
class _Page:
    event: dict
    args: dict
    lines: list[str]
    kind: str
    total: int
    available: int
    bounds: tuple[int, int] | None = None


def _page(event, args, body, footer, counts):
    lines = body.splitlines()
    meta = footer.splitlines()
    before, shown, available, omitted = counts
    # The word "filtered" may describe the time selection alone. Only flag
    # textual selection with an explicit argument and a reduced result set.
    filtered = event["filtered"] and before > available
    if omitted:
        kind = "filtered_omitted" if filtered else "omitted"
    elif filtered:
        kind = "filtered"
    elif not event["filtered"] and before == shown and "Filtering Applied:" not in meta:
        kind = "full"
    else:
        return None
    return _Page(event, args, lines, kind, before, available)


def _bounds(tool, args, body, footer):
    """Only compare anchored displays. Do not certify a shared input or clock."""
    if not archived_output(tool, body, footer, args):
        return None
    # Keep the request, displayed clock and actual text together. A relative
    # duration on its own is not an anchor. A future upper bound is not closed.
    receipt = log_funnel.visible_totals(args, body + footer)
    if not receipt or receipt["multiple_containers"]:
        return None
    bounds = _time_bounds(args, footer, require_closed=True)
    if not bounds or None in bounds[:2] or bounds[0] >= bounds[1]:
        return None
    return bounds[:2]


def _comparison(part, complete):
    """First later complete display of the same source, irrespective of its contents."""
    if part.bounds is None:
        return None
    start, end = part.bounds
    for full in complete:
        if full.event["turn"] < part.event["visible_from"]:
            continue
        left, right = full.bounds
        if (left, right) == (start, end):
            relation = "same"
        elif left <= start and right >= end:
            relation = "contains"
        elif left > end or right < start:
            relation = "disjoint"
        else:
            relation = "partial"
        return {
            "call": full.event["call"],
            "visible_from": full.event["visible_from"],
            "shown": len(full.lines),
            "interval": relation,
            "includes_visible_text": Counter(part.lines) <= Counter(full.lines),
        }
    return None


def comparison_text(info):
    span = {
        "same": "页脚时段相同",
        "contains": "页脚时段覆盖前页时段",
        "disjoint": "两个页脚时段不相交",
        "partial": "页脚时段有交集，未覆盖前页全段",
    }[info["interval"]]
    text = "含有前页全部可见行的文本" if info["includes_visible_text"] else "没有重现前页全部可见文本"
    return f"{span}，{text}。无法确认两次读取来自同一批日志，也无法据此确认未展示的行已经补齐。"


def _references(pages):
    refs, seen = [], {}
    ordered = sorted(pages, key=lambda p: (p.event["visible_from"], p.event["call"]))
    complete = {}
    for page in ordered:
        if page.kind == "full" and page.bounds is not None:
            complete.setdefault(_log_source(page.args), []).append(page)
    for page in ordered:
        # A full second response cannot identify unseen rows of the first.
        # It can provide context but must never erase a measured omission.
        if page.kind == "full":
            continue
        call = page.event["call"]
        summary = {
            "call": call,
            "visible_from": page.event["visible_from"],
            "kind": page.kind,
            "before_filtering": page.total,
            "shown": len(page.lines),
            "available": page.available,
            "omitted": page.available - len(page.lines),
        }
        if page.event.get("literal_null") == ["exclude_filter"]:
            summary["literal_exclude"] = True
        key = (json.dumps(page.args, sort_keys=True), tuple(page.lines), page.total, page.available)
        original = seen.setdefault(key, call)
        if original != call:
            summary["repeat_of"] = original
        elif comparison := _comparison(page, complete.get(_log_source(page.args), ())):
            summary["comparison"] = comparison
        refs.append(summary)
    return refs


def inspect(record, trace):
    """Check the scope of a final statement, never propose a change to the answer."""
    if (
        not isinstance(record, dict)
        or record.get("record_only")
        or not isinstance(trace, dict)
        or trace.get("state") not in ("review", "no_flags")
    ):
        return None
    report = parse_report(record)
    claims = [
        (i, scope) for i, item in enumerate((report or {}).get("not_causes", [])) if (scope := _claim(item))
    ]
    has_fact = any(f.get("code") == "visible_log_conflict" for f in trace.get("findings", []))
    if not claims and not has_fact:
        return None
    args = {}
    turns, events, linked = _normalize(record, None, args, {})
    reported = trace.get("events")
    if (
        not linked
        or turns != trace.get("turns")
        or not isinstance(reported, list)
        or len(reported) != len(events)
    ):
        return None
    facts = visible_claims.conflicts(record, trace, report, args) if report and has_fact else {}
    services = {s for _, (s, _) in claims}
    pages = []
    for event, body, footer, counts in validated_pages(record, events, args, services):
        if event != reported[event["call"] - 1]:
            return None
        params = args[event["call"]]
        if event.get("literal_null") not in (None, ["exclude_filter"]):
            continue
        if page := _page(event, params, body, footer, counts):
            tool = record["tool_calls"][event["call"] - 1]
            page.bounds = _bounds(tool, params, body, footer)
            pages.append(page)
    items = [
        {"claim": f"not_causes.{i}", "field": "why", "service": "frontend", "pages": [], "counterexample": fact}
        for i, fact in facts.items()
    ]
    for index, (service, pod) in claims:
        if index in facts:
            continue
        scoped = [
            p for p in pages if p.event["service"] == service and (not pod or p.args["pod_name"] == pod)
        ]
        if refs := _references(scoped):
            items.append({"claim": f"not_causes.{index}", "field": "why", "service": service, "pages": refs})
    return {"version": 1, "report_turn": turns, "items": items} if items else None


def markdown(view):
    if not view:
        return ""
    lines = [
        "## 排除服务时的日志覆盖范围",
        "",
        f"第 {view['report_turn']} 轮最终报告引用日志未见错误或异常。",
    ]
    for item in view["items"]:
        lines.extend(["", f"### {item['service']} · {item['claim']}.{item['field']}", ""])
        if fact := item.get("counterexample"):
            lines.append(
                f"- 调用 #{fact['call']} 从第 {fact['visible_from']} 轮可见。"
                f"{visible_claims.statement(fact)}。可核对{visible_failures.location(fact)}。"
                "只计这页内能核实的请求，不将不同页相加。"
            )
            continue
        for page in item["pages"]:
            prefix = f"- 调用 #{page['call']} 从第 {page['visible_from']} 轮可见。"
            if "repeat_of" in page:
                lines.append(prefix + f"查询参数、所示行和计数与 #{page['repeat_of']} 相同。")
                continue
            if page.get("literal_exclude"):
                prefix += "排除条件为字符串 null，可能过滤含该字样的日志。"
            if page["kind"] != "omitted":
                prefix += f"查询指定了文本筛选，工具报告筛选前共 {page['before_filtering']} 行。"
            text = f"本页所对应的结果共 {page['available']} 行，显示 {page['shown']} 行"
            if page["omitted"]:
                text += f"，省略 {page['omitted']} 行"
            lines.append(prefix + text + "。")
            if info := page.get("comparison"):
                lines.append(
                    f"  - 后续调用 #{info['call']} 在第 {info['visible_from']} 轮展示全部 {info['shown']} 行。"
                    + comparison_text(info)
                )
    if all(i.get("counterexample") for i in view["items"]):
        lines.extend(["", "请复核原文和查询时段。这些记录能反驳笼统的无错描述，不能确定服务根因或整体错误率。"])
        return "\n".join(lines) + "\n"
    lines.extend(
        [
            "",
            (
                "这些计数是各页日志行数，可能重叠，不能相加或当成请求数。"
                "请核对查询窗口、容器和筛选条件，必要时把结论限定在所见片段。"
                "仅凭这些页面无法确定其他记录是否含有错误，也不能判定排除结论有误。"
            ),
        ]
    )
    return "\n".join(lines) + "\n"
