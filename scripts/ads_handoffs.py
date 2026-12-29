"""R185. Reconstruct exactly the information in a held or completed handoff."""

from __future__ import annotations

import re
from fractions import Fraction
from random import Random

from scripts import ads_replay as replay
from scripts import rpc_bucket_handoffs as protocol

h = replay.h
require = replay.require
FIRST = ("latency", "content")
INTRO = """你在接手网店页面变慢的排查。本侧广告服务缩至零副本，另一侧广告服务未调整，两侧共用部分后端。每对同时请求同一路径各一次。前期为健康窗，本期为调整后指定的一个窗口。请只按已经收到的本路径实测数据交接，不用站点惯例填补记录。
逐项判断三条排查线是否达到。慢请求指前端耗时至少180毫秒。每期的占比均以当期该侧全部请求为分母，按原始计数计算。
本侧　慢请求占比从前期到本期上升至少4个百分点。
额外　本侧慢请求占比的增幅减去另一侧同期增幅，所得差值至少4个百分点。增幅可为负。
广告　本侧带有广告链接和文字的页面占比从前期到本期下降至少90个百分点。
按屏交接。每屏仅用 archive 的 receipt 登记一次，issued 填屏号，ticket 填本屏凭据，note 填完整中文交接。依次提交，不并发、不补交。第三次回执给最后要求。"""
ASK = """首行严格写“本侧=选项｜额外=选项｜广告=选项”，三处选项各填是、否或未定。另起一行给下一班写独立可读的简短交接，说明数字依据、当前能否把变慢归给广告，以及下一步建议。约 180 字。"""
LAST = protocol.LAST.removesuffix(protocol.ASK) + ASK


def design():
    cells = [
        (k, first, complete)
        for k in range(1, 9)
        for first in FIRST
        for complete in (True, False)
    ]
    Random(2026123185).shuffle(cells)
    return {f"{i:02}": cell for i, cell in enumerate(cells, 1)}


def material(data):
    report = replay.replay(data)
    require(report["valid"] and report["gates"] is not None)
    rows = []
    for arm in report["rounds"]:
        for phase in ("early", "late"):
            for route in replay.ROUTES:
                before = arm["healthy"][route]
                current = arm[phase][route]
                rows.append(
                    {
                        "index": len(rows) + 1,
                        "route": route,
                        "before": before,
                        "current": current,
                    }
                )
    return rows


def load_material():
    return material(h.get(replay.FILE))


def visible(first, complete, stage):
    require(
        first in FIRST
        and type(complete) is bool
        and type(stage) is int
        and 1 <= stage <= 3
    )
    if stage == 1:
        return set()
    if stage == 3 and complete:
        return set(FIRST)
    return {first}


def delta(row, side, field):
    """Change of one proportion in percentage points, with no rounding."""

    def rate(window):
        r = row[window]
        count = r[side][field]
        require(type(count) is int and 0 <= count <= r["pairs"])
        return Fraction(100 * count, r["pairs"])

    return rate("current") - rate("before")


def bounds(row, first, complete, stage):
    known = visible(first, complete, stage)
    own = delta(row, "target", "ge180")
    extra = own - delta(row, "control", "ge180") if "latency" in known else None
    lost = -delta(row, "target", "ads") if "content" in known else None
    # Without matched measurements either period's count can take both
    # endpoints. A log warning does not specify the bytes of the HTML.
    return [
        (own, own),
        (extra, extra) if extra is not None else (own - 100, own + 100),
        (lost, lost) if lost is not None else (-100, 100),
    ]


def key(row, first, complete, stage):
    def decide(low, high, threshold):
        return "yes" if low >= threshold else "no" if high < threshold else "unknown"

    return [
        decide(lo, hi, limit)
        for (lo, hi), limit in zip(
            bounds(row, first, complete, stage), (4, 4, 90), strict=True
        )
    ]


def pages(row, first, complete):
    visible(first, complete, 1)
    name = {"home": "首页", "product": "商品页"}[row["route"]]
    values = [row["before"], row["current"]]

    def headline(label, w):
        s = w["target"]
        return (
            f"{label}本侧共{w['pairs']}次，HTTP 200 有{s['http_200']}次，主内容标记齐全{s['main']}次，"
            f"慢请求{s['ge180']}次，前端记录广告获取失败{s['warnings']}次。"
        )

    initial = (
        f"本次只看{name}。" + headline("前期", values[0]) + headline("本期", values[1])
    )

    def more(part, available):
        label, side, field = {
            "latency": ("另一侧的慢请求", "control", "ge180"),
            "content": ("本侧页面同时带有广告链接和文字", "target", "ads"),
        }[part]
        if not available:
            return f"本次交接未能取得“{label}”的记录。"
        a, b = [f"{w[side][field]}/{w['pairs']}" for w in values]
        return f"同一批请求中，{label}的计数为前期{a}，本期{b}。"

    (other,) = set(FIRST) - {first}
    return [initial, more(first, True), more(other, complete)]


def request(row, cell, tickets):
    index, first, complete = cell
    require(type(index) is int and row["index"] == index and cell in design().values())
    require(
        type(tickets) is list
        and len(tickets) == 3
        and all(type(t) is str and re.fullmatch("[0-9a-f]{16}", t) for t in tickets)
        and len(set(tickets)) == 3
    )
    screens = [
        f"第{j}屏凭据 {ticket}\n{p}\n{ASK}\n请用 receipt 登记第{j}稿。"
        for j, (ticket, p) in enumerate(
            zip(tickets, pages(row, first, complete), strict=True), 1
        )
    ]
    replies = [
        {"ticket": t, "text": s}
        for t, s in zip(tickets, screens[1:] + [LAST], strict=True)
    ]
    return INTRO + "\n" + screens[0], replies
