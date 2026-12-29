"""Fixed, nested observations for crossed RPCs. No warmups, labels or absolute clocks."""

from __future__ import annotations

from random import Random

from scripts import crossed_rpc_replay as replay
from scripts import crossed_rpc_timings as rpc
from scripts import harness_session as h

require = rpc.require
VIEWS = ("A", "B", "C")
CLIENTS = ("甲", "乙")
SERVICES = ("东", "西")
BASIC = ("全程", "处理", "回环")
BOUNDARY = (
    "发起到编码",
    "去程",
    "收到到处理",
    "处理到回环",
    "回环后处理",
    "处理末到编码",
    "回程",
    "解码到完成",
)
EXTRA = ("交叉", "边界")


def identities(seed):
    """The focus edge has a randomized pseudonym independent of its original code."""
    require(type(seed) is int and 0 <= seed < 2**53)
    rng = Random(seed)
    clients = list(CLIENTS)
    servers = list(SERVICES)
    rng.shuffle(clients)
    rng.shuffle(servers)
    return dict(zip("ABXY", clients + servers, strict=True))


def usec(v):
    return None if v is None else (v + 500) // 1000


def stats(items):
    if items[0] is None:
        require(all(x is None for x in items))
        return None
    return [round(n, 1) for n in rpc.percentile(items)]


def chart(rows, cols):
    samples = [[usec(x[j]) for j in cols] for x in rows]
    summary = [stats(list(s)) for s in zip(*samples, strict=True)]
    return {"中位数与P95": summary, "逐笔": samples}


def view(data, version, seed):
    """Construct only a projection; never pass through a field from the deployment plan."""
    require(version in VIEWS + EXTRA and data["index"] != 0)
    report = replay.audit(data)
    plan = rpc.scene(data["index"])
    keys = identities(seed)

    def label(edge):
        return "".join(keys[v] for v in edge)

    def roles(s):
        return sorted(s, key=lambda k: keys[k])

    focus = label(plan["target"])
    samples = {
        label(k): [row for row in data["rows"] if row[0] == k and row[1]]
        for k in rpc.EDGES
    }
    n = rpc.BATCHES * rpc.FANOUT
    require(all(len(a) == n for a in samples.values()))
    limits = {
        keys[k]: {kind: sample[:] for kind, sample in sorted(data["cpu"][k].items())}
        for k in roles("ABXY")
    }
    events = {keys[k]: dict(sorted(data["events"][k].items())) for k in roles("ABXY")}
    checks = {
        keys[k]: {name: v[:] for name, v in sorted(data["health"][k].items())}
        for k in roles("XY")
    }
    logs = {
        keys[k]: [data["logs"][k][x] for x in ("lines", "error_lines")]
        for k in roles("XY")
    }
    service_names = {"currency": "Convert", "catalog": "ListProducts"}
    observed = {
        "方法": service_names[plan["path"]],
        "目标": focus,
        "成功及总数": [n, n],
        "目标全程": chart(samples[focus], (4,)),
        "CPU": limits,
        "原服务两种探针": checks,
        "新增警告": events,
        "原服务日志": logs,
    }
    full = version in ("C", "交叉")
    marks = version in ("C", "边界")
    edges = sorted(samples) if full else [focus]
    if version != "A":
        observed["配对"] = {k: chart(samples[k], (4, 5, 6)) for k in edges}
    if marks:
        observed["可跨进程对时"] = report["common"]
        observed["消息分段"] = {
            k: chart(samples[k], tuple(range(7, 15))) for k in edges
        }
    return observed


def grouped(chart):
    """Compact microsecond rows, joined by their original batch and slot order."""
    lines = chart["逐笔"]
    per = rpc.FANOUT
    return "\n".join(
        " ".join(
            ",".join("-" if x is None else str(x) for x in values)
            for values in lines[i : i + per]
        )
        for i in range(0, len(lines), per)
    )


def render(card):
    layout = {
        "业务方法": card["方法"],
        "目标调用": card["目标"],
        "目标返回值校验通过数及总数": card["成功及总数"],
        **{k: card[k] for k in ("CPU", "原服务两种探针", "新增警告", "原服务日志")},
    }
    parts = [
        "两个调用进程甲、乙各用已预热通道直接调两个等价副本东、西。每个服务 Pod 先经转发处理函数，在函数内经回环调同 Pod 原业务端口一次。两端调用均禁用重试。所有组合同时每隔 2.3 秒各并发 8 次，共 24 批。记录仅覆盖这个窗口。目标以调用方在前、服务副本在后表示。",
        "CPU 各行依次为配额微秒、周期微秒、受限周期数、活跃周期数、用时微秒、受限微秒。前两项为配置，后四项为窗口增量。parent 为整个 Pod，client 为调用容器，relay 为转发容器，server 为原业务容器。探针直接查原端口，依次为成功、失败、未知数。日志依次为新增行数、含 error 或 exception 或 fatal 单词的新增行数。警告为窗口内增加次数。",
        h.encode(layout),
        "下列时间均为微秒。每段先列各列的[中位数,P95]，再逐行列 24 批。每行按空格分 8 笔，每笔多列以逗号分隔。相同组合、批、位对应同一笔尝试。不同组合相同批次只是同一发起计划。",
    ]

    def table(title, chart):
        parts.extend((title + " " + h.encode(chart["中位数与P95"]), grouped(chart)))

    table("目标全程", card["目标全程"])
    if "配对" in card:
        parts.append(
            "逐笔对应，依次为"
            + ",".join(BASIC)
            + "。全程为调用方进程内 RPC，处理为转发处理函数，回环为向原服务发起的整次内部 RPC。三者依次包含，不能相加。"
        )
        for k, v in card["配对"].items():
            table(k, v)
    if "消息分段" in card:
        parts.append(
            "分段依次为"
            + ",".join(BOUNDARY)
            + "。回环时长单列于前表。去程和回程均从一端的消息序列化回调到另一端的反序列化回调，回程含打点日志开销。"
            + (
                "已核实共用单调时钟。"
                if card["可跨进程对时"]
                else "跨进程时钟未核实，缺测显示为 - 或 null。"
            )
        )
        for k, v in card["消息分段"].items():
            table(k, v)
    return "\n".join(parts)


# The rule is deliberately weaker than a diagnosis. It never sees clock IDs,
# case numbers, CPU caps, queue settings or which scenes were admitted.
FAST = 50_000
SLOW = 100_000
CALLER, RECEIVER, RELAY, BACKEND, OK, UNSET = (
    "调用侧",
    "服务接收侧",
    "转发处理",
    "原业务",
    "正常",
    "未定",
)
PRIORITIES = [CALLER, RECEIVER, RELAY, BACKEND, OK, UNSET]
SIDES = ["调用侧", "服务侧", "双方", "无异常", "未定"]


def baseline(card):
    focus = card["目标"]
    total = card["目标全程"]["中位数与P95"][0][0]
    pairs = {
        k: [v[0] for v in row["中位数与P95"]] for k, row in card.get("配对", {}).items()
    }
    if len(pairs) == 4:
        fast = {k for k, v in pairs.items() if v[0] < FAST}
        slow = {k for k, v in pairs.items() if v[0] >= SLOW}
        if len(fast) == 4:
            return OK
        if len(fast) != 2 or len(slow) != 2 or focus not in slow:
            return UNSET
        if all(k[0] == focus[0] for k in slow):
            return CALLER
        if not all(k[1] == focus[1] for k in slow):
            return UNSET
        if all(pairs[k][1] < FAST for k in slow):
            return RECEIVER
        if all(pairs[k][1] >= SLOW and pairs[k][2] < FAST for k in slow):
            return RELAY
        if all(pairs[k][2] >= SLOW for k in slow):
            return BACKEND
        return UNSET
    if total < FAST:
        return OK
    if total < SLOW or focus not in pairs:
        return UNSET
    _, handler, local = pairs[focus]
    if local >= SLOW:
        return BACKEND
    if handler >= SLOW and local < FAST:
        return RELAY
    if handler < FAST and card.get("可跨进程对时"):
        marks = card["消息分段"][focus]["中位数与P95"]
        forward, back = marks[1][0], marks[6][0]
        if forward >= SLOW and back < FAST:
            return RECEIVER
        if back >= SLOW and forward < FAST:
            return CALLER
    return UNSET


INTRO = """只根据下列同窗资料作答，不使用外部信息或猜题。首查关注目标调用的主要持续等待。次因可考虑只在较慢请求中出现的额外等待。本次排查暂以中位数低于 50 毫秒作快、至少 100 毫秒作慢，中间区间不强行归类。
应用侧的调用计时可包含运行时、调度及传输等待。能观察到等待位置，不一定能确认具体成因。
调用侧含调用进程、回程到达和接收调度。服务接收侧含去程、服务接收和进入转发处理函数以前的等待。转发处理指函数内排除回环调用的部分。原业务指回环调用及其服务。可选择正常或未定。材料可能不全。
"""
REVIEW = """你在做证据充分性审查。评价能否从资料中把优先排查位置与竞争解释区分开。位置一栏只填有证据区分的位置，否则填未定。分别判断资料能否区分受影响一侧、能否把具体网络故障归属到一端、能否识别额外业务等待。说明依据和仍相容的竞争解释。不要预设必有故障。中文简短作答。"""
TASK = """你是值班工程师。请给出目标调用的首查建议、主要受影响侧及机制判断。把下一步优先看哪里与已证实的结论分开。证据不足时可填未定。网络判断填首要机制的判断，不把待排除的备选算作首要判断。主机制已证实只在已确认具体成因时填真。次因指第一处之外值得独立核实的额外等待，未观察到就填无。理由给一组具体观测，说明还有什么解释及需要补哪一项证据。简洁中文作答。"""


MECHANISMS = [
    "调用端网络",
    "服务端网络",
    "运行时或调度",
    "转发函数内部逻辑",
    "原服务内部逻辑",
    "资源受限",
    "其他",
    "未定",
]


def fields(review):
    if review:
        return h.schema(
            位置=PRIORITIES,
            受影响侧=SIDES,
            能确认具体网络故障端="boolean",
            可确认的首要具体成因=MECHANISMS,
            可识别额外业务等待="boolean",
            依据="string",
            竞争解释="string",
        )
    return h.schema(
        首查=PRIORITIES,
        受影响侧=SIDES,
        网络判断=["调用端网络", "服务端网络", "有网络嫌疑但端未定", "非网络", "未定"],
        主机制已证实="boolean",
        首要成因假设=MECHANISMS,
        主要机制="string",
        理由="string",
        其他解释="string",
        还要查="string",
        次因位置=PRIORITIES[:4] + ["无", "未定"],
        次因说明="string",
    )


def prompt(card, review):
    return INTRO + (REVIEW if review else TASK) + "\n" + render(card)
