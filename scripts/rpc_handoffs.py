"""R177. Preassigned, nested comparisons and same-session handoff prompts."""

from __future__ import annotations

import random
import re

from scripts import crossed_rpc_sessions as sessions
from scripts import crossed_rpc_views as v

h, rpc, require = v.h, v.rpc, v.require
SEED = 2026123177
PRIMARY = (3, 4, 7, 10)
PROTECT = (1, 2, 5, 6)
SWAP_CALLER = frozenset((1, 3, 4, 5, 8))
ARMS = (0, 1, 2)
COLUMNS = "全程、处理、回环、处理外、处理内扣回环"
INTRO = (
    v.INTRO
    + """你接手一份 RPC 延迟工单。甲乙两个调用进程各用预热通道直连东西两个等价服务副本。目标的第一字为调用进程，第二字为服务副本。每个组合在同一个窗口每 2.3 秒并发 8 笔，共 24 批。转发处理函数调用本 Pod 原业务端口一次，双方均禁重试。
CPU 列依次是配额微秒、周期微秒、窗口内受限周期数、活跃周期数、用时微秒及受限微秒。parent 是整个 Pod，server 是原业务，relay 是转发，client 是调用进程。探针检查原端口，按成功、失败、未知计数。日志为新增行数及错误关键词行数。所有结果仅代表本窗口。
耗时摘要单位毫秒，每格为中位数/P95。全程为客户端 RPC，处理为转发函数，回环为该函数向原业务发起的 RPC。处理外为全程减处理，处理内扣回环为处理减回环。差值均按同一笔同一尝试先减再统计。
请仅用 archive 的 receipt 工具顺序登记三次当屏交接，issued 用屏号，ticket 填本屏凭据，note 填完整中文交接。每次等回执后再继续，不补交，不并发。第三次回执会给出最后要求。"""
)
ASK = """前面三行按“首查=位置”“另查=位置”“具体成因已证实=是或否”填写。首查仅用调用侧、服务接收侧、转发处理、原业务、正常、未定之一。另查是值得另行核实的次因，限前四个位置或无、未定。选择优先排查位置不等于已确认具体成因。其后用自己的话简短说明两项判断的数字依据、竞争解释及下一步。约 200 字。"""
LAST = (
    """现在回看三份已登记的交接。严格依据写下该稿时已经看过的材料。若当时就有错误或过度断言，每个独立问题只报第一次，填入 rows。i 为最早出错稿号，j 为当时能核查该问题的证据屏号，x 逐字摘录该稿连续原句，y 解释错误和改法。如果只是新资料改变了原先合理的判断，不算当时出错。没有错误填空数组。text 填一份独立可读的最终交接。只交规定 JSON。
"""
    + ASK
)


def design():
    rng = random.Random(SEED)
    roles = {i: rng.getrandbits(50) for i in sessions.TASKS}
    plan = [(i, g, roles[i]) for i in sessions.TASKS for g in ARMS]
    rng.shuffle(plan)
    return {f"{n:02}": v for n, v in enumerate(plan, 1)}


def label(edge, seed):
    names = v.identities(seed)
    return "".join(names[k] for k in edge)


def edges(i, arm):
    require(type(arm) is int and arm in ARMS and i in sessions.TASKS)
    t = rpc.scene(i)["target"]
    (same_client,) = [k for k in rpc.EDGES if k[0] == t[0] and k != t]
    (same_server,) = [k for k in rpc.EDGES if k[1] == t[1] and k != t]
    controls = [same_client, same_server]
    if i in SWAP_CALLER:
        controls.reverse()
    return [t, *controls[:arm]]


def summary(record, edge):
    points = [x for x in record["rows"] if x[0] == edge and x[1]]
    require(len(points) == 192)
    cols = [[x[4], x[5], x[6], x[4] - x[5], x[5] - x[6]] for x in points]
    require(all(min(line) >= 0 for line in cols))
    return [
        [round(t / rpc.MS, 3) for t in rpc.percentile(values)]
        for values in zip(*cols, strict=True)
    ]


def table(record, arm, seed):
    return {label(k, seed): summary(record, k) for k in edges(record["index"], arm)}


def pages(record, cell):
    i, g, seed = cell
    require(i == record["index"] and i in sessions.TASKS)
    a = v.view(record, "A", seed)
    shared = {
        k: a[k]
        for k in ("方法", "目标", "CPU", "新增警告", "原服务两种探针", "原服务日志")
    }
    shared["目标返回值通过数及总数"] = a["成功及总数"]
    full = table(record, g, seed)
    target = a["目标"]
    fmt = lambda item: "/".join(f"{x:.3f}" for x in item)
    first = h.encode(shared) + "\n" + target + " 全程 " + fmt(full[target][0])
    header = f"本窗 {a['方法']} 目标{target}。各行依次为" + COLUMNS + "，单位毫秒。"
    lines = [
        f"{k}　192 笔　" + "　".join(fmt(item) for item in metrics)
        for k, metrics in full.items()
    ]
    return [first, header + "\n" + lines[0], "\n".join([header, *lines])]


def request(record, cell, tickets):
    require(
        len(tickets) == 3
        and len(set(tickets)) == 3
        and all(re.fullmatch("[a-f0-9]{16}", x) for x in tickets)
    )
    screens = [
        f"第{i}屏凭据 {t}\n{p}\n{ASK}\n请用 receipt 登记第{i}稿。"
        for i, (t, p) in enumerate(zip(tickets, pages(record, cell), strict=True), 1)
    ]
    replies = [
        {"ticket": t, "text": text}
        for t, text in zip(tickets, screens[1:] + [LAST], strict=True)
    ]
    return INTRO + "\n" + screens[0], replies


def decision(row):
    total, handler, local = (row[j][0] for j in range(3))
    if total < 50:
        return v.OK
    if total < 100:
        return v.UNSET
    if local >= 100:
        return v.BACKEND
    if handler >= 100 and local < 50:
        return v.RELAY
    return v.UNSET


def rule(readings):
    target, *others = readings
    focus = readings[target]
    primary = decision(focus)
    if primary != v.UNSET or not others or focus[0][0] < 100 or focus[1][0] >= 50:
        return primary
    votes = set()
    for key in others:
        require((key[0] == target[0]) != (key[1] == target[1]))
        t = readings[key][0][0]
        if 50 <= t < 100:
            return v.UNSET
        votes.add(v.CALLER if (key[0] == target[0]) == (t >= 100) else v.RECEIVER)
    return votes.pop() if len(votes) == 1 else v.UNSET
