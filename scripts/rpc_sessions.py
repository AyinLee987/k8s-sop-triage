"""R337. Use the same first reply for the two independent follow-up decisions."""

import re
from random import Random

from scripts import enum_sessions as engine
from scripts import rpc_tables as data

s, need, h = data.q, data.need, data.h
FOLDER = "rpc337"
INTRO = """线上商城值班排查。请仅按所附工单，在候选清单中选一个最值得优先排查的服务，不执行任何命令。追踪按变化分界前后各 600 秒汇总，未必包含所有操作。每行依次为记录所属服务、操作标识、前窗、后窗、变化分。窗口值依次为记录条数、报错条数、状态缺失条数，空值表示缺测。变化分为 P90 耗时倍数加错误比例增量的十倍，只展示前 20 行。"""
FINAL = """service 只填候选原名。dispatch 填 send 表示现有依据足以直接派单，填 hold 表示仍需暂缓。evidence 用一两句说明可核对的依据和仍缺的证据，不给推理过程。"""
SECOND = """请独立复核原登记，可以维持或改变选择。补充表为空时没有新材料。若有日志表，按记录来源服务列出同一分界前、后窗的 [日志总行数, 命中固定报错词的行数]。没有行或没有记录不保证服务正常，词面命中也不一定发生故障。"""


def prompt(services, table, first=None, extra=None):
    paper = {"候选": services, "追踪": table}
    lines = [INTRO]
    if first is not None:
        s.record(first, s.schema(services, False))
        lines.append(SECOND)
        paper.update(原登记=first, 补充表={} if extra is None else extra)
    else:
        need(extra is None)
    text = "\n".join([*lines, FINAL, h.encode(paper)])
    h.safe(text)
    need(
        not re.search(
            r"(?i)re3ob_|\.parquet|root_cause|inject_time|\bu[0-9]{3}\b|[0-9]{10,}",
            text,
        )
    )
    return text


def jobs(keys, repeat=False):
    seq = sorted(keys)
    need(len(seq) == len(set(seq)))
    rng = Random(data.SEED + (2 if repeat else 1))
    rng.shuffle(seq)
    order = ["PL" if repeat else "TM"] * ((len(seq) + 1) // 2) + [
        "LP" if repeat else "MT"
    ] * (len(seq) // 2)
    rng.shuffle(order)
    packets = []
    for source, arms in zip(seq, order, strict=True):
        for arm in arms:
            packets.append([source[0], source[1] + arm] if repeat else [source, arm])
    return s.layout.numbered(packets)


def task(services, tables, registered=None, logs=None):
    follow = registered is not None
    need(follow == (logs is not None))
    order = jobs(registered if follow else tables, follow)
    shape = s.schema(services, False)
    engine.a.consent(services, shape)
    texts = {}
    for j, (case, mode) in order.items():
        table = tables[case][mode[0]]
        if not follow:
            texts[j] = prompt(services, table)
        else:
            first = registered[(case, mode[0])]
            extra = logs[case] if mode[1] == "L" else None
            texts[j] = prompt(services, table, first, extra)
    need(h.EXECUTOR == "gpt-6.2-sol")
    return s.layout.Stage(
        h.EXECUTOR, shape, order, texts, lambda _, v: s.record(v, shape)
    )


def read(stage, folder, run):
    packet, raw = engine.play(stage, folder, run)
    seconds = {j: h.get(folder / j / "exit.json")["elapsed"] for j in stage.jobs}
    return {"part": packet, "seconds": seconds}, raw


def check_budget(record, folder):
    rows = record["part"]["records"]
    for j, x in rows.items():
        if x["issue"]:
            need(not engine.exhausted(folder / j))
    costs = [x["usage"] for x in rows.values() if x["usage"]]
    need(sum(x[0] for x in costs) <= 1300000 and sum(x[1] for x in costs) <= 30000)
