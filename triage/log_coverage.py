"""Local coverage check for broad clean-log statements in explicit exclusions.

The tool's display counters refer to lines from one query. Even a complete
page cannot establish the investigation window or whether a service was healthy.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

from triage.boutique import SERVICES
from triage.frontend_failures import visible_log_pages
from triage.log_window import _ns
from triage.trajectory import (
    _current_app,
    _integer,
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
_COUNT = r"(?:[0-9]{1,12}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})"
_TOTAL = re.compile(rf"Total logs found before filtering: ({_COUNT})")
_DISPLAY = re.compile(
    rf"Display: Showing (?:all ({_COUNT}) (?:filtered )?logs|"
    rf"latest ({_COUNT}) of ({_COUNT}) (?:filtered )?logs \(({_COUNT}) omitted\))"
)


def _claim(item):
    why = item.get("why")
    if not isinstance(why, str):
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


def _number(value):
    return int(value.replace(",", ""))


@dataclass(repr=False)
class _Page:
    event: dict
    args: dict
    lines: list[str]
    kind: str
    total: int
    available: int


def _page(event, args, body, footer):
    lines = body.splitlines()
    meta = footer.splitlines()
    totals = [s for s in meta if s.startswith("Total logs found before filtering:")]
    displays = [s for s in meta if s.startswith("Display:")]
    containers = [s for s in meta if re.match(r"- Containers?(?: Name)?:", s, re.IGNORECASE)]
    if containers and containers not in (["- Container: server"], ["- Container Name: server"]):
        return None
    if len(totals) != 1 or len(displays) != 1 or not lines:
        return None
    total = _TOTAL.fullmatch(totals[0])
    display = _DISPLAY.fullmatch(displays[0])
    if not total or not display:
        return None
    before = _number(total[1])
    shown = _number(display[1] or display[2])
    available = _number(display[3]) if display[3] else shown
    omitted = _number(display[4]) if display[4] else 0
    if (
        shown != len(lines)
        or shown + omitted != available
        or available > before
        or (args.get("limit") is not None and shown > (_integer(args["limit"], 1) or 0))
        or any(args.get(k) is not None and not isinstance(args[k], str) for k in ("filter", "exclude_filter"))
    ):
        return None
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


def _window_covers(full, part):
    left, right = (_ns(full.args.get(k)) for k in ("start_time", "end_time"))
    start, end = (_ns(part.args.get(k)) for k in ("start_time", "end_time"))
    if None not in (left, right, start, end):
        return left <= start < end <= right
    if not full.event["open_end"] or not part.event["open_end"]:
        return False
    a, b = full.event["start_s"], part.event["start_s"]
    if a is None or b is None:
        return all(p.args.get("start_time") in (None, "") for p in (full, part))
    return a <= b < 0


def _supplements(full, part):
    """Suppress a redundant prompt only. Relative query clocks can still move."""
    return (
        full.kind == "full"
        and _log_source(full.args) == _log_source(part.args)
        and full.total >= part.total
        and _window_covers(full, part)
        and Counter(part.lines) <= Counter(full.lines)
    )


def _references(pages):
    refs, seen = [], {}
    for page in sorted(pages, key=lambda p: (p.event["visible_from"], p.event["call"])):
        if page.kind == "full" or any(_supplements(other, page) for other in pages):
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
    if not claims:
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
    services = {s for _, (s, _) in claims}
    pages = []
    for event, body, footer in visible_log_pages(record, events, services):
        if event != reported[event["call"] - 1]:
            return None
        params = args[event["call"]]
        if not _current_app(params) or event.get("literal_null") not in (None, ["exclude_filter"]):
            continue
        if page := _page(event, params, body, footer):
            pages.append(page)
    items = []
    for index, (service, pod) in claims:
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
