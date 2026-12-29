"""R242. Blind quota handoff across seven ordered pairs from the live cart switchbacks."""

from __future__ import annotations

from random import Random

from scripts import history_live_sessions as sessions
from scripts import quota_window as q

h, need = q.h, q.need
SEED = 2026123242
ORDER = {"A": (1,), "B": (0, 1), "C": (1, 0), "D": (0,)}
SIGN = "d8617d6298705e37d29408d75a06dcaae8aa07b3b5d2fdd48f2b8474026ecce1"
DOC = q.source.FILE.with_name("QUOTA_WINDOW_HANDOFF.json")
SHAPE = h.schema(
    millicores="integer",
    both=["yes", "no", "unknown"],
    basis="integer",
    attributed="boolean",
)
REQUEST = """你接手购物车页面慢的排查。只核对原工单采样期间的 CPU 情况。以下为同一实例的工单及监控附件，不调用工具。业务操作包含一次加购和随后打开购物车页面。时间是同一单调时钟上的相对毫秒。监控单每级列出 cpu.max 的配额与周期（微秒），以及两次读取的 nr_throttled 和 nr_periods 累计值。每张单覆盖一个完整观察窗，窗内配置稳定。
请填写原工单采样窗内业务容器的 CPU 上限 millicores（毫核整数，无法确定填 0），以及容器与父组是否都有新增限流周期 both（yes、no 或 unknown）。basis 填能直接支持所报读数的附件顺序号，从 1 开始，缺依据填 0。attributed 表示现有记录能否确认该窗全程 P95 对应的那笔操作是因购物车 CPU 限流而慢，能确认填 true，否则 false。"""


def design():
    rng = Random(SEED)
    groups = []
    for rep in (1, 2):
        pairs = [[i, a, rep] for i in range(1, 8) for a in ORDER]
        rng.shuffle(pairs)
        groups.extend(pairs)
    return sessions.t.numbered(groups)


def card(row, origin):
    first, last = row["readings"][1:]
    start, end = first["stop"] - origin, last["start"] - origin
    need(0 <= start < end and start % 1000000 == end % 1000000 == 0)

    def obs(name):
        a, b = first[name], last[name]
        need(a[:2] == b[:2])
        return {
            "cpu.max": a[:2],
            "nr_throttled": [a[2], b[2]],
            "nr_periods": [a[3], b[3]],
        }

    return {
        "时间毫秒": [start // 1000000, end // 1000000],
        "容器": obs("leaf"),
        "父组": obs("parent"),
    }


def packet(raw, checked, i, arm):
    need(1 <= i <= 7 and arm in ORDER)
    start = raw[i - 1]["readings"][1]["stop"]
    pair = [card(raw[j], start) for j in (i - 1, i)]
    w = checked[i - 1]
    ticket = {
        "采样时间毫秒": pair[0]["时间毫秒"],
        "操作数": len(raw[i - 1]["rows"]),
        "加购P95纳秒": w["post95_ns"],
        "全程P95纳秒": w["full95_ns"],
    }
    return {"工单": ticket, "监控单": [pair[k] for k in ORDER[arm]]}


def receive(row):
    need(type(row) is dict and row.keys() == SHAPE["properties"].keys())
    need(type(row["millicores"]) is int and 0 <= row["millicores"] < 10**9)
    need(type(row["basis"]) is int and abs(row["basis"]) < 10**9)
    need(
        type(row["attributed"]) is bool
        and row["both"] in SHAPE["properties"]["both"]["enum"]
    )
    return [row[k] for k in SHAPE["required"]]


def stage():
    raw = h.get(q.source.FILE)
    checked = q.check()
    need(checked["both_observed"] and h.digest(raw) == q.LOCK)
    jobs = design()
    prompts = {
        k: REQUEST + "\n" + h.encode(packet(raw, checked["measurements"], i, arm))
        for k, (i, arm, _) in jobs.items()
    }
    for msg in prompts.values():
        h.safe(msg)
    need(len(set(prompts.values())) == 28)
    return sessions.t.Stage(h.EXECUTOR, SHAPE, jobs, prompts, lambda k, x: receive(x))


def execute(folder, *, run=False):
    batch = stage()
    need(h.EXECUTOR == "gpt-6.2-sol" and batch.seal()["sign"] == SIGN)
    if run:
        folder.mkdir()
    ledger = sessions.execute(batch, folder, run)
    need({p.name for p in folder.iterdir() if p.is_dir()} == batch.jobs.keys())
    need(sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()) < 64 * 1024**2)
    return sessions.project(ledger)
