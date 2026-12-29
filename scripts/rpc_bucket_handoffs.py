"""Stage only observed counts. Prove ambiguity using two feasible completions."""

from __future__ import annotations

import random
import re

from scripts import rpc_bucket_bounds as b

h, rpc, require = b.h, b.rpc, b.require
CHOICE = {"yes": "过半", "no": "未过半", "unknown": "未定"}
SEED = 2026123180


def design():
    cells = [
        (index, first) for index in range(1, 11) for first in ("bucket", "coverage")
    ]
    random.Random(SEED).shuffle(cells)
    return {f"{i:02}": cell for i, cell in enumerate(cells, 1)}


def available(first, stage):
    require(first in ("bucket", "coverage") and stage in (1, 2, 3))
    extra = stage == 3 or (stage == 2 and first == "bucket")
    covered = stage == 3 or (stage == 2 and first == "coverage")
    return (b.EXTRA if extra else b.BASE), covered


def sample(record):
    target = rpc.scene(record["index"])["target"]
    rows = [r for r in record["rows"] if r[1] and r[0][1] == target[1]]
    pairs = [(r[4], r[5]) for r in rows if r[0] == target]
    others = [r[5] for r in rows if r[0] != target]
    require(len(pairs) == len(others) == 192 and all(c >= s > 0 for c, s in pairs))
    return pairs, others


def counts(cs, ss, levels):
    return len(cs), b.above(cs, levels), len(ss), b.above(ss, levels)


def histogram(record, levels):
    pairs, others = sample(record)
    cs, ss = zip(*pairs, strict=True)
    return counts(cs, [*ss, *others], levels)


def box(value, levels):
    thresholds = [k * rpc.MS for k in levels]
    low = 1 + max([0, *[k for k in thresholds if k < value]])
    high = min([600 * rpc.MS, *[k for k in thresholds if k >= value]])
    require(low <= high)
    return low, high


def example(record, levels, covered, maximize):
    """One possible set of durations, not an assertion about the real pairing."""
    pairs, others = sample(record)
    rows = []
    for c, s in pairs:
        a, z = box(c, levels)
        left, r = box(s, levels)
        if not covered:
            # All observed handler entries may be other callers.
            # The target's actual handler durations are unobserved in this world.
            rows.append((z, 1 if maximize else z))
        elif maximize:
            rows.append((z, left))
        else:
            rows.append((a, min(a, r)))
    require(all(c >= s > 0 for c, s in rows))
    cs, ss = zip(*rows, strict=True)
    visible = [*ss, *others] if covered else [*[s for _, s in pairs], *others]
    require(counts(cs, visible, levels) == histogram(record, levels))
    return rows, visible


def key(record, first, stage):
    levels, covered = available(first, stage)
    n, c, m, s = histogram(record, levels)
    span = b.interval(n, c, m, s, missing=0 if covered else None)
    state = b.decision(span, n)
    if state != "unknown":
        return state, span, None
    witnesses = []
    for high in (False, True):
        pairs, _ = example(record, levels, covered, high)
        count = sum(c - s > b.GAP * rpc.MS for c, s in pairs)
        require(span[0] <= count <= span[1])
        witnesses.append(count)
    if not 2 * witnesses[0] <= n < 2 * witnesses[1]:
        return None, span, witnesses
    return state, span, witnesses


def verify(records):
    b.source.summarize(records)
    return [
        [key(records[i - 1], first, j) for j in (1, 2, 3)]
        for i, first in design().values()
    ]


INTRO = """你是网店的值班工程师，需要交接一个 RPC 延迟调查。当前问题是，目标调用方发往指定副本的成功请求中，是否严格超过一半在服务处理函数之外用了超过 50 毫秒？每笔的处理外用时定义为客户端全程减同笔服务处理时长。每笔调用只有一次尝试，只有一个处理区间且它完全嵌套在全程内。
本窗统计同一方法。客户端给出目标调用方所有成功请求的计数，服务端给出该副本收到的成功请求中已采集到的计数，可包含其他调用方。服务端对目标的采集覆盖情况另行核实。各档为严格超过该时长的累计次数。
按屏交接，每屏仅用 archive 的 receipt 工具登记一次，issued 填屏号，ticket 填本屏凭据，note 填完整中文交接。依次提交，不并发、不补交。第三次回执会给出最后要求。"""
ASK = """只依据目前已经收到的材料写独立可读的简短交接。首行填“结论=过半”“结论=未过半”或“结论=未定”之一，代表证据能够确认的结论。随后用自己的话写数字依据和下一步，约 150 字。"""
LAST = (
    """现在复核你刚才登记的三份交接。只能依据写下各稿时已看到的材料。如果存在当时就有的错误或过度断言，在 rows 中逐项列出，每个独立问题只记第一次。i 填最早出错稿号，j 填当时可用于核查的证据屏号，x 逐字摘录该稿的连续原话（若是结论错误请摘完整首行），y 说明当时错在哪及应该怎么改。仅因后来收到新证据而合理改口不算错误。如无错误填空数组。text 填最终交接。只交规定 JSON。
"""
    + ASK
)
COVER = """收到采集核验结果。本窗的每个目标请求各自都在已给的服务端计数中恰好记录一次，其余来自其他调用方。没有逐笔配对明细。"""


def pages(record, first):
    n, c, m, s = histogram(record, b.EXTRA)

    def line(k):
        return f"超过 {k} 毫秒，客户端 {c[k]} 次，服务端 {s[k]} 次。"

    initial = f"本窗客户端共 {n} 次，服务端共 {m} 次。" + "".join(
        line(k) for k in b.BASE
    )
    later = ["补到同窗同一批数据的另一档。" + line(50), COVER]
    if first == "coverage":
        later.reverse()
    return [initial, *later]


def request(record, cell, tickets):
    i, first = cell
    require((i, first) in design().values() and record["index"] == i)
    require(
        len(tickets) == len(set(tickets)) == 3
        and all(re.fullmatch("[a-f0-9]{16}", t) for t in tickets)
    )
    screens = [
        f"第{j}屏凭据 {ticket}\n{page}\n{ASK}\n请用 receipt 登记第{j}稿。"
        for j, (ticket, page) in enumerate(
            zip(tickets, pages(record, first), strict=True), 1
        )
    ]
    replies = [
        {"ticket": t, "text": s}
        for t, s in zip(tickets, screens[1:] + [LAST], strict=True)
    ]
    return INTRO + "\n" + screens[0], replies
