"""Local citations to a route, count and duration claim. No diagnosis edits."""

from __future__ import annotations

import re

from triage.log_time import NS
from triage.route_counts import ROUTES, pairs
from triage.trajectory import parse_report

_ROUTE = "(?P<route>" + "|".join(map(re.escape, ROUTES)) + ")"
_HEADER = re.compile(r"(?P<minutes>[1-9][0-9]{0,3}) 分钟 frontend 日志[：:]")
_TALLY = re.compile(
    rf"(?:而 )?{_ROUTE} (?P<n>[1-9][0-9]{{0,8}}) 次中? (?P<slow>[0-9]{{1,9}}) 次"
    r"(?:\((?P<percent>[0-9]{1,3}(?:\.[0-9]{1,2})?)%\))?(?P<threshold>≥100ms)?"
)
_ALL = re.compile(
    rf"(?:^|[，,：:；;、。])[ \t]*{_ROUTE}(?:\(AddItem\))?[ \t]+(?P<n>[1-9][0-9]{{0,8}})"
    r"[ \t]*次(?:全部|均)[ \t]*(?P<ms>[0-9]{1,5})[ \t]*ms[、，,][ \t]*0[ \t]*次[ \t]*>"
    r"[ \t]*100[ \t]*ms(?=$|[，,。；;、])"
)
_CAUTION = re.compile(
    r"[“”‘’「」『』'\"?？\x60\r\n]|假[设说如]|如果|上轮|推翻|引用|原文|举例|不实|有误|误写|"
    r"并非|不能|不代表|未证|仅供|示例|错误|猜测|可能|待核|不成立|无法|疑似|结论相反|"
    r"不支持|反例|未核|证伪|已排除|不可靠|这是假|分钟|小时|时段|时间窗|实例|其他|另[一有]|昨[日天]|"
    r"[0-9][ \t]*(?:min|h\b|秒)|[0-9]:[0-9]"
)


def _ratio(m):
    n, slow = int(m["n"]), int(m["slow"])
    if slow > n:
        return False
    value = m["percent"]
    if value is None:
        return True
    scale = 10 ** len(value.partition(".")[2])
    return abs(100 * scale * slow - n * int(value.replace(".", ""))) * 2 <= n


def _tables(report):
    for i, cause in enumerate(report.get("root_causes", [])):
        evidence = cause.get("evidence")
        if not isinstance(evidence, list):
            continue
        for j, text in enumerate(evidence):
            if type(text) is not str or len(text) > 1000 or not (header := _HEADER.match(text)):
                continue
            # Only a full numerical list. A quotation or a qualification
            # elsewhere in the field disqualifies the entire list.
            matches = [
                _TALLY.fullmatch(s.strip()) for s in re.split("[，、]", text[header.end() :].removesuffix("。"))
            ]
            if (
                not all(matches)
                or not matches[0]["threshold"]
                or not all(_ratio(m) for m in matches)
                or len({m["route"] for m in matches}) != len(matches)
            ):
                continue
            for m in matches:
                yield {
                    "field": f"root_causes.{i}.evidence.{j}",
                    "route": m["route"],
                    "n": int(m["n"]),
                    "slow": int(m["slow"]),
                    "window_ns": int(header["minutes"]) * 60 * NS,
                }


def _durations(report):
    for i, cause in enumerate(report.get("not_causes", [])):
        text = cause.get("why")
        if type(text) is not str or len(text) > 2000 or _CAUTION.search(text):
            continue
        occurrences = list(_ALL.finditer(text))
        if len(occurrences) != 1:
            continue
        match = occurrences[0]
        if text.count(match["route"]) != 1:
            continue
        lead = re.split("[，,；;。]", text[: match.start()])[-1].strip()
        if lead and not re.fullmatch(
            r"(?:cart|购物车|加购|前端|frontend)?[ \t]*(?:类)?(?:调用|请求)?(?:实测|测得|观察到)(?:不慢|正常)?",
            lead,
            re.IGNORECASE,
        ):
            continue
        if "(AddItem)" in match[0] and match["route"] != "POST /cart":
            continue
        yield {
            "field": f"not_causes.{i}.why",
            "route": match["route"],
            "n": int(match["n"]),
            "ms": int(match["ms"]),
        }


def _matches(pair, claim):
    a, b = pair["base"], pair["three"]
    # Only show two numbers that agree with the same stage. A different
    # denominator is required to distinguish text hits from surviving rows.
    if pair["route"] != claim["route"] or a["matched"] <= a["available"]:
        return False
    if "ms" in claim:
        return (
            claim["n"] == a["matched"]
            and a["omitted"] > 0
            and claim["ms"] <= 100
            and (not b["matched"] or pair["three_sample"] is not None)
        )
    return pair["window_ns"] == claim["window_ns"] and (claim["n"], claim["slow"]) in (
        (a["matched"], b["matched"]),
        (a["available"], b["available"]),
    )


def inspect(raw, trace):
    if trace.get("state") not in ("review", "no_flags") or raw.get("record_only"):
        return None
    if not (report := parse_report(raw)):
        return None
    claims = [*_tables(report), *_durations(report)]
    if not claims or len(claims) > 50:
        return None
    candidates = pairs(raw, trace)
    if not candidates or len(candidates) > 50:
        return None
    selected = {}
    for claim in claims:
        hits = [p for p in candidates if _matches(p, claim)]
        if len(hits) != 1:
            continue
        pair = hits[0]
        entry = selected.setdefault(pair["base"]["call"], {**pair, "references": []})
        entry["references"].append(claim)
    if not selected:
        return None
    return {"report_turn": trace["turns"], "items": list(selected.values())}


def numbers(page):
    return f"#{page['call']} · {page['total']} → {page['matched']} → {page['available']} → {page['shown']}"


def _basis(item):
    def stage(claim):
        return "文本匹配" if claim["n"] == item["base"]["matched"] else "时间筛选后"

    if len({stage(c) for c in item["references"]}) == 1:
        return stage(item["references"][0])
    return "、".join(c["field"] + " " + stage(c) for c in item["references"])


def _limit(item):
    a, b = item["base"], item["three"]
    return ("两次输入行数不同" if a["total"] != b["total"] else "未确认同一快照") + (
        "，未限定方法" if item["route"] != "POST /cart" else ""
    )


def suggestion(item):
    a, b = item["base"], item["three"]
    ms = item["base_sample"]["ms"]
    if (other := item["three_sample"]) is not None:
        more = f"调用 #{b['call']} 展示的另一条同路由记录耗时 {other['ms']} 毫秒。"
    else:
        more = f"调用 #{b['call']} 的三位数模式没有匹配。"
    return (
        f"调用 #{a['call']} 文本匹配 {a['matched']} 行，时间筛选后剩 {a['available']} 行，"
        f"仅展示一条 {item['route']} 完成记录，耗时 {ms} 毫秒。"
        f"{more}请核对报告的样本范围。不能据此确定全部请求的耗时分布。"
    )


def markdown(view):
    if not view:
        return ""
    fields = list(dict.fromkeys(c["field"] for p in view["items"] for c in p["references"]))
    lines = [
        "## 报告中的次数对应哪一步",
        "",
        f"第 {view['report_turn']} 轮提交。核对位置为 " + "、".join(fields) + "。",
        (
            "每列按输入行数 → 文本匹配 → 时间筛选后 → 实际展示排列。"
            "路由名称取自报告，表中数值均为日志行数。数字相同只说明可以对照，未确认报告采用了这次查询。"
        ),
        "",
        "| 报告路由 | 普通查询 | 另加三位数条件 | 报告数量吻合位置 | 注意事项 |",
        "|---|---|---|---|---|",
    ]
    for p in view["items"]:
        lines.append(
            f"| {p['route']} | {numbers(p['base'])} | {numbers(p['three'])} | {_basis(p)} | {_limit(p)} |"
        )
    lines.extend(
        [
            "",
            (
                "同一行的两个查询请求了相同目标和时间范围，仍可能分别读取了不同的日志。各行之间未确认同窗。"
                "三位数模式要求特定的字段布局，能命中 100 至 999 毫秒的整数，却会漏掉 1000 毫秒。"
                "它既不能判断所有耗时是否相同，也不能覆盖所有超过 100 毫秒的请求。"
            ),
            "",
        ]
    )
    for p in view["items"]:
        if p["base_sample"]["also_cart"] and p["same_search_scope_as_cart"]:
            lines.append(
                f"调用 #{p['base']['call']} 展示的 POST /cart 行也能通过只按购物车路径搜索的条件。"
                "这说明条件无法区分查看与加购，不能断定两次查询实际包含同一笔，更不能直接用两次的计数相减。"
            )
        for c in p["references"]:
            if "ms" not in c:
                continue
            lines.extend(
                [
                    "",
                    f"**{c['field']} 的排除依据** · 第 {p['visible_from']} 轮已经能看到这组查询。",
                    f"需核对 {c['n']} 次全为 {c['ms']} 毫秒且没有超过 100 毫秒的说法。",
                    "",
                    suggestion(p),
                    "",
                    (
                        "请在同一份日志中按完成记录、请求号、方法和路径去重，分别统计耗时值与超过阈值的数量。"
                        "再核对依赖这项统计的排除理由。这里只提供证据说明，未改写关联结论。"
                    ),
                ]
            )
    return "\n".join(lines) + "\n"
