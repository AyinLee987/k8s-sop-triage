"""R320. Stable presentation order and cheap first-mention controls for handoffs."""

from __future__ import annotations

import re

from scripts.history_screen import strip_decision

SPLIT = r"(?<=[。！？；])"
SERVICE = (
    r"推荐(?:服务|系统|模块|组件|接口|调用|链路|入口|侧|端|层|进程|容器|节点|实例|Pod|RPC)"
    r"|推荐(?!优先|先|排查|核查|查看|检查|使用|采用|考虑|把|将|去|再)"
    r"|(?<![a-z0-9])(?:recommendation|recommender|rec)(?:[-_ ]?(?:service|svc))?(?![a-z0-9])"
)
TERMS = {
    "app": (
        r"应用(?:层|侧|端|内|进程|程序|自身|本身|逻辑|处理|代码|排队|阻塞|等待|慢|延迟|停顿|卡顿)"
        r"|应用(?=$|[\s。！？；，、,：:）)])"
        r"|(?:线程池?|工作线程|服务端|服务内部|进程内|处理器|业务逻辑|业务代码|调度|入口函数|handler)"
        r"(?:内部|自身|发生|调度|分发|出现|处理|存在|内|被|的|有|\s){0,3}"
        r"(?:排队|阻塞|等待|延迟|慢|停顿|卡顿|耗尽|积压|饱和|争用|睡眠)"
        r"|(?:GC|垃圾回收)(?:停顿|暂停)|(?<![a-z0-9])(?:application|app|sleep)(?![a-z0-9])"
    ),
    "network": (
        r"网络|丢包|重传|传输层|链路拥塞"
        r"|(?:传输|链路|入向|出向|入站|出站|去程|回程|建连|握手|网卡)"
        r"\s*(?:时延|延迟|等待|慢|抖动|超时|拥塞|阻塞)"
        r"|(?<![a-z0-9])(?:network|netem|tcp|rtt|packet loss|retransmission)(?![a-z0-9])"
    ),
}
CLAUSE = r"[，,]|但是|然而|不过|(?=而是)|但|却"
AFFIRM = (
    r"首选|首查|优先(?:考虑|检查|排查|核查|查|怀疑|定位|判断|看|验证|方向|级最高)"
    r"|先(?:查|排查|核查|检查|看|怀疑|考虑)|倾向|偏向|更偏|首要|主要(?:原因|怀疑|是|问题)"
    r"|主因|根因|归因|认定|判定为|判断为|指向|更符合|更支持|更像|[最更]可能|最可疑"
    r"|导致|造成|引起|而是|(?<![a-z])(?:prefer|prioritize|most likely|root cause)(?![a-z])"
)
REJECT = (
    r"不|没|未|无法|难以|并非|排除|证据不足|存疑|是否|候选|备选|假设|假如|如果|若"
    r"|待查|待核|待确认|(?<!更)(?<!最)可能|或许|尚需|尚待|而非"
    r"|(?<![a-z])(?:no|not|unlikely|unclear|unknown|either)(?![a-z])"
)
ALTERNATIVES = r"或|还是|二选一|两种|均可|都有可能|都可能|(?<![a-z])or(?![a-z])"
QUESTION = r"[？?]"
FLAGS = re.IGNORECASE | re.ASCII


def rules():
    """Return only JSON data so the baseline can be locked before reading labels."""
    return {
        "version": "R320-v1",
        "decision": "history_screen.strip_decision, restore leading whitespace",
        "order": "notes 1..n then report 0, splitlines 1..n, strip and omit empty",
        "split": SPLIT,
        "flags": int(FLAGS),
        "service": SERVICE,
        "terms": dict(TERMS),
        "clause": CLAUSE,
        "affirm": AFFIRM,
        "reject": REJECT,
        "alternatives": ALTERNATIVES,
        "question": QUESTION,
        "stance": "one direction and affirmation in a non-rejected clause of a service segment",
    }


def segments(report, notes):
    """Return (source, original line, text) in reading order, never the decision."""
    # The shared validator strips leading blank lines. Put back only that prefix.
    body = report[: len(report) - len(report.lstrip())] + strip_decision(report)
    sources = [*enumerate(notes, 1), (0, body)]
    return [
        (source, line, clean)
        for source, text in sources
        for line, raw in enumerate(text.splitlines(), 1)
        for fragment in re.split(SPLIT, raw)
        if (clean := fragment.strip())
    ]


def _directions(text):
    return [name for name, pattern in TERMS.items() if re.search(pattern, text, FLAGS)]


def cheap(parts):
    """One-based segment ordinals. Absence is zero, including for an empty input."""
    first = {
        side: dict.fromkeys(("service", "term", "both", "stance"), 0) for side in TERMS
    }
    for i, (_, _, text) in enumerate(parts, 1):
        named = re.search(SERVICE, text, FLAGS) is not None
        directions = _directions(text)
        for side, hits in first.items():
            if named:
                hits["service"] = hits["service"] or i
            if side in directions:
                hits["term"] = hits["term"] or i
                if named:
                    hits["both"] = hits["both"] or i
        if not named or not directions or re.search(QUESTION, text):
            continue
        if re.search(ALTERNATIVES, text, FLAGS):
            continue
        for clause in re.split(CLAUSE, text):
            if not re.search(AFFIRM, clause, FLAGS) or re.search(REJECT, clause, FLAGS):
                continue
            sides = _directions(clause)
            if len(sides) == 1:
                hits = first[sides[0]]
                hits["stance"] = hits["stance"] or i
    return first
