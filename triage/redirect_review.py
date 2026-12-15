"""Scope a reported POST /cart client median without assuming a redirect edge."""

from __future__ import annotations

import re

from triage import redirect_history
from triage.locust_pages import summaries
from triage.log_pages import _page_inputs, archived_output, reviewed_events
from triage.trajectory import parse_report

_HOP = re.compile("302|跟随|跳转|重定向|redirect|location", re.IGNORECASE | re.ASCII)
_TIME = r"[0-9]{1,6}[ \t]*(?:ms|毫秒)"
_CLAIM = re.compile(
    r"(?:^|[、，,；;。:：])[ \t]*(?:POST[ \t]+/cart|加购)(?:[ \t]*服务端)?"
    r"[ \t]*(?:(?:(?:约|~|≈|～)[ \t]*)?(?:[0-9]{1,2}|100)[%％][ \t]*)?"
    r"(?P<bracket>[（(])(?P<claim>客户端[ \t]*(?:med(?:ian)?|p50|中位数?)"
    r"[ \t]*(?:(?:为|:|：)[ \t]*)?(?P<median>[1-9][0-9]{0,5})[ \t]*(?:ms|毫秒)[ \t]*"
    rf"(?:=|＝)[ \t]*(?:(?:~|约|≈|～)[ \t]*)?{_TIME}[ \t]*[+＋][ \t]*"
    r"跟随[ \t]*302[ \t]*(?:(?:跳转|重定向)[ \t]*)?(?:到|至)[ \t]*"
    rf"(?:(?:(?:~|约|≈|～)[ \t]*)?{_TIME}[ \t]*的[ \t]*)?"
    r"(?:product[ \t]*页|商品(?:详情)?页))(?P<close>[）)])(?=$|[、，,。；;])",
    re.IGNORECASE | re.ASCII,
)
# Allow only a latency heading or neighboring measurements. Scope changes,
# citations, questions, conditional instructions and withdrawals must not
# change the meaning of the new text. Unknown clauses are skipped.
_HEADING = re.compile(r"(?:解释了?)?(?:全部|部分)?(?:用户(?:可见)?|客户端|服务端)?(?:延迟|时延|耗时|响应时间)")
_MEASURE = re.compile(
    r"(?:GET[ \t]+/|product|cart|checkout|setCurrency|商品页|购物车|下单|首页|[0-9])", re.IGNORECASE | re.ASCII
)
_TOKEN = re.compile(
    r"[0-9]+|[ /+\-–~≈～%％.（）()\t]|GET|product|cart|checkout|setCurrency|GetCart|EmptyCart|ms|"
    r"首页|商品页|购物车|下单|页|中|服务端|客户端|毫秒|耗时|多出|增加|占比|约|的|个|次|"
    r"失败|成功|符合|也|纯|加法|延迟|说明|(?:入口|上游|下游|前端|后端)不是问题",
    re.IGNORECASE | re.ASCII,
)


def _context(before, after):
    for side in (before, after):
        for clause in re.split("[、，,。；;:：]", side):
            clause = clause.strip(" \t")
            if not clause or _HEADING.fullmatch(clause):
                continue
            if not (_MEASURE.match(clause.removeprefix("约").strip(" \t")) and re.search("[0-9]", clause)):
                return False
            offset = 0
            while offset < len(clause):
                if not (token := _TOKEN.match(clause, offset)):
                    return False
                offset = token.end()
    return True


def _strings(value):
    if type(value) is str:
        yield value
    elif type(value) is list:
        for item in value:
            yield from _strings(item)
    elif type(value) is dict:
        for item in value.values():
            yield from _strings(item)


def claim(report):
    """One explicit decomposition in a parenthesis with no competing redirect discussion."""
    picks = []
    for index, cause in enumerate(report.get("root_causes", [])):
        text = cause.get("explains")
        if type(text) is not str or not _HOP.search(text) or len(text) > 2000:
            continue
        occurrences = list(_CLAIM.finditer(text))
        if len(occurrences) != 1:
            continue
        match = occurrences[0]
        if (match["bracket"], match["close"]) not in (("（", "）"), ("(", ")")):
            continue
        start, end = match.span("claim")
        before, after = text[: match.start()], text[match.end() :]
        if _HOP.search(before) or _HOP.search(after) or not _context(before, after):
            continue
        picks.append((index, start, end, int(match["median"])))
    if len(picks) != 1 or sum(bool(_HOP.search(x)) for x in _strings(report)) != 1:
        return None
    index, start, end, median = picks[0]
    return {"field": f"root_causes.{index}.explains", "start": start, "end": end, "median": median}


def _tables(raw, trace, median):
    tables = summaries(raw, trace)
    if not tables or len(tables) > 50 or any(t["post"]["med"] != median for t in tables):
        return []
    # Require supporting visible tables to match the archived tool output.
    params = {}
    events = reviewed_events(raw, trace, params)
    checked = set()
    for event, body, footer, tool, args, _ in _page_inputs(raw, events, params, {"loadgenerator"}):
        if archived_output(tool["result"], body, footer, args):
            checked.add(event["call"])
    if not all(t["call"] in checked for t in tables):
        return []
    return [
        {"call": t["call"], "line": t["post"]["line"], "n": t["post"]["n"], "visible_from": t["visible_from"]}
        for t in tables
    ]


def inspect(raw, trace):
    if trace.get("state") not in ("review", "no_flags") or raw.get("record_only"):
        return None
    if not (report := parse_report(raw)) or not (target := claim(report)):
        return None
    if not (tables := _tables(raw, trace, target["median"])):
        return None
    rows = redirect_history.sequences(raw, trace)
    if not 2 <= len(rows) <= 50:
        return None
    # The second independent session and the first table suffice to flag
    # the mismatch. The actual draft is evaluated only at submission.
    visible = max(sorted(r["visible_from"] for r in rows)[1], min(t["visible_from"] for t in tables))
    return {**target, "report_turn": trace["turns"], "visible_from": visible, "rows": rows, "tables": tables}


def propose(note):
    calls = sorted({r["call"] for r in note["rows"] + note["tables"]})
    return {
        "code": "cart_redirect",
        "field": note["field"],
        "start": note["start"],
        "end": note["end"],
        "replacement": (
            f"可见压测表中 POST /cart 的客户端中位数为 {note['median']} 毫秒。"
            f"{len(note['rows'])} 组同会话记录中，先访问商品页，再加购并收到 302，下一条可见请求是 GET /cart。"
            "未核实逐笔跳转关系，不能据此拆解客户端中位数"
        ),
        "basis": "redirect",
        "calls": calls,
    }


def markdown(note):
    if not note:
        return ""
    lines = [
        "## 商品页在加购之前还是之后",
        "",
        (
            f"第 {note['report_turn']} 轮的 {note['field']} 把客户端中位数拆成加购耗时和跟随 302 访问商品页的耗时。"
            f"第 {note['visible_from']} 轮已能看到下列记录中的至少两组和一张压测表。"
            "建议在最终报告中核对这句话，不能据此认定先前某次查询导致了误判。"
        ),
        "",
        (
            "每行取一个会话。行号按工具结果正文从 1 开始，前后两个数字分别表示请求开始和完成。"
            "间隔从加购完成算到查看购物车开始。"
        ),
        "",
        "| 调用 | 可见轮次 | 商品页 200 | POST /cart 302 | GET /cart | 查看状态 | 间隔（毫秒） |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in note["rows"]:
        cells = [f"{row[name][0]} / {row[name][1]}" for name in ("product", "post", "cart")]
        lines.append(
            f"| #{row['call']} | {row['visible_from']} | "
            + " | ".join(cells)
            + f" | {row['status']} | {row['cart_gap_ns'] / 1_000_000:.6f} |"
        )
    lines.extend(
        [
            "",
            f"可核对的压测表中，POST /cart 的客户端中位数均显示为 {note['median']} 毫秒。各表可能累计了相同请求，不能相加。",
            "",
        ]
    )
    for table in note["tables"]:
        lines.append(
            f"- 调用 #{table['call']} 第 {table['line']} 行，第 {table['visible_from']} 轮可见，累计 {table['n']} 笔。"
        )
    lines.extend(
        [
            "",
            (
                "商品页先于加购。可见日志中的下一次请求是查看购物车。日志可能省略其他请求，"
                "同一会话的相邻记录不足以确认客户端跟随了哪次跳转，也无法逐笔对应压测表。"
                "要拆解客户端耗时，需再核对每次操作的跳转目标和分段计时。"
            ),
        ]
    )
    return "\n".join(lines) + "\n"
