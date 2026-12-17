"""Local arithmetic on an explicit checkout series in a terminal report.

An order count, one pre-payment interval and its full list must occur together.
The same cause must give the exact observed range. A separate user-side median
never establishes the median of that interval. No tool contents are consulted.
"""

from __future__ import annotations

import re

from triage.holmes_io import history
from triage.trajectory import object_services, parse_report

_NUMBER = r"[1-9][0-9]{0,8}"
_UNIT = r"(?:ms|毫秒)"
_DASH = r"(?:[-–—~～]|至|到)"
_TIME = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?"
_PERIOD = rf"(?:{_TIME}{_DASH}{_TIME}|(?:上述|该|本)?(?:时段|时间段|窗口|区间)内?)"
_START = r"(?:上一(?:步|次)?处理(?:完成|结束)?|最后(?:一次|一个)?下游(?:调用)?(?:响应|返回))"
_END = r"(?:支付(?:服务)?|payment(?:service)?)(?:开始(?:处理)?|处理开始)"
_STAGE = rf"{_START}(?:→|->|到|至){_END}"
_SERIES = re.compile(
    rf"(?:在?{_PERIOD}的?)?(?:共|全部|合计)?(?P<count>[1-9][0-9]{{0,2}})(?:单|笔订单|笔下单|次下单)"
    rf"""[,，:：]?['‘“"]?{_STAGE}['’”"]?(?:的)?(?:间隔|耗时)?"""
    rf"(?:分别|依次|逐笔)?(?:为|是|[:：])[:：]?(?P<values>{_NUMBER}(?:[/、]{_NUMBER}){{4,998}}){_UNIT}"
    r"(?:[,，]无一小值)?[.。]?"
)
_LIST = r"(?<![0-9])(?:[0-9]+(?:ms|毫秒)?[/、,，]){2}[0-9]"
# In an individual order's timestamp, the seconds in "HH:MM:SS 单" are not a sample count.
_ANOTHER = re.compile(rf"{_LIST}|(?<![0-9:.])[0-9]+(?:单|笔订单|笔下单|次下单)|中位|p50")
_ROUTE = r"(?:checkout(?:service)?|下单服务)(?:→|->|到|至)(?:payment(?:service)?|支付服务)"
_LATENCY = r"(?:延迟|时延|耗时|间隔)"
_MEDIAN = (
    rf"(?P<prefix>约|大约|近似)?(?:中位数?|p50 ?)(?:为|是|[:：=])?"
    rf"(?P<approx>约为?|大约|约等于|[~～≈])?(?P<reported>{_NUMBER}){_UNIT}(?P<suffix>左右|上下)?"
)
_RANGE = rf"(?P<low>{_NUMBER}){_UNIT}?{_DASH}(?P<high>{_NUMBER}){_UNIT}"
_CAUSE = re.compile(
    rf"(?:(?:{_ROUTE}(?:的)?(?:charge)?(?:调用|请求)?(?:方向上?)?|{_STAGE})(?:的)?)?"
    rf"(?:被?(?:引入|出现|增加)了?|存在)?(?:{_LATENCY})?(?:为|是)?(?:大?约为?|[~～≈])?"
    rf"{_RANGE}"
    rf"(?:(?:(?P<paren>[(（])|[,，]){_MEDIAN}(?(paren)[)）]))?(?:的?{_LATENCY})?[.。]?"
    r"(?:[:：](?P<note>.+))?"
)
_PERCENT = r"(?:[0-9]{1,2}(?:\.[0-9]+)?|100(?:\.0+)?)"
_SHARE = (
    rf"下单(?:接口|请求)?(?:多出|增加|新增|额外)的?(?:大?约)?{_RANGE}中(?:的)?(?:大?约)?"
    rf"{_PERCENT}(?:[%％]?{_DASH}{_PERCENT})?[%％][(（]"
)
_MEASURED = re.compile(
    rf"(?P<share>{_SHARE})?(?:该段|该区间|这组数据|上述样本)?实测(?:的)?{_MEDIAN}"
    rf"(?(share)[)）])(?=$|[，,。；;…]|约?占|相当于)"
)
_USER_MEDIAN = re.compile(r"(?:用户侧|用户端|前端)(?:下单)?(?:请求)?(?:耗时|延迟)?(?:中位数?|p50)")
_UNCERTAIN = re.compile(
    r"[?？]|不是|并非|未必|是否|不确定|可能|如果|假设|例如|举例|其中|部分样本|仅选|"
    r"不成立|不属实|不正确|不可信|未证实|无法确认|否认|撤回|推翻|更正|误写|不能证明|"
    r"指(?:的)?(?:是)?(?:用户侧|用户端|前端|其他接口|另一接口)|与该段无关"
)


def _compact(text):
    if not isinstance(text, str):
        return ""
    # Do not silently turn two numeric tokens into one (including P99 250ms).
    text = re.sub(r"[ \t]+", " ", text.lower())
    return re.sub(r"(?<![0-9]) | (?![0-9])", "", text)


def _series(evidence, *, preserve_order=False):
    rows = [evidence] if isinstance(evidence, str) else evidence
    if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
        return None
    found = None
    for i, row in enumerate(rows):
        text = _compact(row)
        match = _SERIES.fullmatch(text)
        if not match:
            if not text or _ANOTHER.search(text):
                return None
            continue
        values = list(map(int, re.split(r"[/、]", match["values"])))
        if not preserve_order:
            values.sort()
        if found or len(values) != int(match["count"]) or len(values) % 2 == 0:
            return None
        found = ("evidence" if isinstance(evidence, str) else f"evidence.{i}", values)
    return found


def _statement(field, match, median):
    value = int(match["reported"])
    return {
        "field": field,
        "reported_ms": value,
        "approximate": bool(match["prefix"] or match["approx"] or match["suffix"]),
        "delta_ms": median - value,
    }


def _item(i, root):
    if root.get("mechanism") not in ("app", "network"):
        return None
    services = object_services(root["object"])
    if not services or set(services) - {"checkoutservice", "paymentservice"}:
        return None
    series = _series(root.get("evidence"))
    cause = _compact(root.get("cause"))
    if not series or not re.search(_LATENCY, cause) or not (scope := _CAUSE.fullmatch(cause)):
        return None
    source, values = series
    if (values[0], values[-1]) != (int(scope["low"]), int(scope["high"])):
        return None
    note = scope["note"] or ""
    if (
        _UNCERTAIN.search(note)
        or _ANOTHER.search(note)
        or any(m["low"] != scope["low"] or m["high"] != scope["high"] for m in re.finditer(_RANGE, note))
    ):
        return None

    middle = values[len(values) // 2]
    claims = [_statement("cause", scope, middle)] if scope["reported"] else []
    explains = _compact(root.get("explains"))
    # A parenthetical value following the share of added checkout time must
    # repeat the cause's median. Never compare the user-side median itself.
    measured = _MEASURED.match(explains)
    tail = explains[measured.end() :] if measured else explains
    if re.search(r"中位|p50", _USER_MEDIAN.sub("", tail)) or (measured and _UNCERTAIN.search(explains)):
        return None
    if measured:
        if measured["share"] and not scope["reported"]:
            return None
        claims.append(_statement("explains", measured, middle))
    if len({c["reported_ms"] for c in claims}) != 1 or not claims[0]["delta_ms"]:
        return None
    return {
        "claim": f"root_causes.{i}",
        "source": source,
        "count": len(values),
        "min_ms": values[0],
        "max_ms": values[-1],
        "median_ms": middle,
        "claims": claims,
    }


def inspect(record, trace):
    """Use only the final structured decision already linked by the trajectory reader."""
    if not isinstance(record, dict) or record.get("record_only") or not isinstance(trace, dict):
        return None
    messages = history(record)
    turn = trace.get("turns")
    result = record.get("result", record.get("analysis"))
    if (
        trace.get("state") not in ("review", "no_flags")
        or type(turn) is not int
        or not isinstance(messages, list)
        or not messages
        or not all(isinstance(m, dict) for m in messages)
        or sum(m.get("role") == "assistant" for m in messages) != turn
        or messages[-1].get("role") != "assistant"
        or messages[-1].get("tool_calls")
        or not isinstance(result, str)
        or messages[-1].get("content") != result
        or not (report := parse_report(record))
    ):
        return None
    items = [item for i, root in enumerate(report["root_causes"]) if (item := _item(i, root))]
    return {"version": 1, "report_turn": turn, "items": items} if items else None


def both_exact(item):
    """An explanation-only edit would leave a second exact, conflicting statement."""
    return {c["field"] for c in item["claims"] if not c["approximate"]} == {"cause", "explains"}


def markdown(view):
    if not view:
        return ""
    lines = ["## 下单耗时中位数复核", "", f"以下仅复算第 {view['report_turn']} 轮最终报告列出的数字。"]
    for item in view["items"]:
        name, count, median = item["claim"], item["count"], item["median_ms"]
        lines.extend(
            [
                "",
                (
                    f"`{name}.{item['source']}` 列出 {count} 笔下单的支付开始前间隔，"
                    f"范围为 {item['min_ms']}–{item['max_ms']} 毫秒。排序后的第 {count // 2 + 1} 个值是 {median} 毫秒。"
                ),
                "",
            ]
        )
        if both_exact(item):
            lines.extend(["根因和说明都写了精确值，请一起核对两处。已暂停单独改写说明。", ""])
        for claim in item["claims"]:
            delta = claim["delta_ms"]
            label = "约 " if claim["approximate"] else ""
            action = (
                "这是近似表述，建议核对取整口径。"
                if claim["approximate"]
                else f"若指所列样本，建议将该组中位数写为 {median} 毫秒。"
            )
            lines.append(
                f"- `{name}.{claim['field']}` 写作{label}{claim['reported_ms']} 毫秒，"
                f"复算值比该数值{'高' if delta > 0 else '低'} {abs(delta)} 毫秒。{action}"
            )
    lines.extend(["", "这项复算无法确认样本是否完整，也不能替代用户侧下单中位数或判定延迟原因。"])
    return "\n".join(lines) + "\n"
