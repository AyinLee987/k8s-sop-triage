"""R225. Same-session revision after a real, frozen first page."""

from __future__ import annotations

from pathlib import Path
from random import Random

from scripts import monitor_restore_attribution as a
from triage import monitor_revision_reader as reader

h, require, trial = a.h, a.require, a.trial
INDEX = trial.ROOT / "MONITOR_RESTORE_INDEX.json"
SEED = 2026123225
LOCK = "6723c02a4767e24a84b398685d2a804774e381cbc959a3c19694251fbd68804b"
ARMS = "ABC"
TASK = """你在交接线上前端故障。上一位已从保留的原件补回一张前端日志页。还可以补一页，也可以停止。目标是尽量保全两项最低缺口，效果相同时少补、节省参考 token。工单和日志可能来自不完全相同的请求集合。日志预览做过压缩。
当前统计仅基于已展开证据，verified 为去重核实业务完成数，count_min 为按数量约束至少有多少条无法同时计入工单，rank_min 为按耗时分位数约束的同一缺口下限。两项可能重叠，任一大于 0 就需核对范围。都为 0 只说明证据不足。slow 为至少 180 毫秒。
每张日志页数据依次是到达批次、补回代价、原行数、预览行数、预览完成行、其中慢行、5xx 行、有耗时下单行。当前菜单最左另加选择编号。可见行统计不能当作独立业务请求数。
你必须在同一会话分两次独立调用 archive.receipt。用 issued 填菜单编号或停止编号。第一次仅登记初选，不消耗补页名额。等登记回包后，根据可用信息复核，可保留或更改。第二次才执行终选。禁止并行或一次发出两次。即使停止也要提交两次。"""
ACK = "初选已登记，尚未执行。请复核，保留或修改后再提交终选。"
HINT = {
    "A": "",
    "B": "索引估算依次为编号、可新增核实完成数。",
    "C": "索引估算依次为编号、可新增核实完成数、其中下单数、慢请求数、5xx 数。各类可能重叠。",
}
NOTE = "新增数取相对当前已核实记录的差，多不保证缺口变化。"


def material():
    data = h.get(INDEX)
    require(
        h.digest(data)
        == "7edfb652031f0de6fb779370a20770482e3e8d1d2e6218e07ef9108fdb5a7cba"
    )
    cases = {**trial.archive(), **a.transfer.archive()}
    records = {}
    for name, items in data.items():
        case = cases[name]
        lookup = {v[0]: i for i, v in enumerate(case["pages"], 1)}
        for first, stats in items:
            start = lookup[first]
            require([p[0] for p in stats] == [item for item in lookup if item != first])
            initial = a.effects(case, (start,))
            for item, n, *extra in stats:
                require(
                    a.effects(case, (start, lookup[item]))[0] - initial[0] == n
                    and all(0 <= x <= n for x in extra)
                )
            status = (
                "enough"
                if not a.loss(case, (start,))
                else "impossible"
                if a.best_loss(case, (start,))
                else "open"
            )
            records[name, first] = {
                "case": case,
                "start": start,
                "stats": stats,
                "status": status,
            }
    require(len(records) == 22)
    return records


def menu(record, reverse):
    return list(reversed(record["stats"])) if reverse else record["stats"]


def report(state):
    return h.encode(
        dict(zip(("verified", "count_min", "rank_min"), state, strict=True))
    )


def packet(record, reverse, arm):
    case, start = record["case"], record["start"]
    ps = case["pages"]
    ids = {v[0]: i for i, v in enumerate(ps, 1)}
    batch = {x: i for i, x in enumerate(sorted({p[1] for p in ps}), 1)}

    def info(i):
        row = ps[i - 1]
        return [batch[row[1]], *row[2:]]

    pages = menu(record, reverse)
    visible = [[j, *info(ids[p[0]])] for j, p in enumerate(pages, 1)]
    init = report(a.effects(case, (start,)))
    prompt = "\n".join(
        [
            TASK,
            "工单 " + h.encode(case["ticket"]),
            "上次拿到的页在补回前 " + h.encode(info(start)),
            "当前统计 " + init,
            "剩余菜单 " + h.encode(visible),
            f"停止编号 {len(pages) + 1}",
            trial.END,
        ]
    )
    message = ACK
    if arm != "A":
        stats = [[j, *p[1 : 2 if arm == "B" else 5]] for j, p in enumerate(pages, 1)]
        message += HINT[arm] + NOTE + h.encode(stats)
    replies = [
        message,
        *[report(a.effects(case, (start, ids[p[0]]))) for p in pages],
        init,
    ]
    packet = {
        "input": {"model": h.EXECUTOR, "effort": "high", "prompt": prompt},
        "schema": trial.SHAPE,
        "replies": replies,
    }
    h.safe(h.encode(packet))
    return packet


def prepare():
    materialized = material()
    rng = Random(SEED)
    groups = [
        (c, f, b)
        for (c, f), r in materialized.items()
        for b in (False, True)
        if not b or r["status"] == "open"
    ]
    rng.shuffle(groups)
    jobs = [
        [c, f, b, a] for c, f, b in groups for a in rng.sample(list(ARMS), len(ARMS))
    ]
    slots = {f"{i:03}": job for i, job in enumerate(jobs, 1)}
    packets = {k: packet(materialized[c, f], b, a) for k, (c, f, b, a) in slots.items()}
    require(len(packets) == 84)
    return slots, packets, h.digest([slots, packets, reader.protocol().TOOL])


def receipts(folder, calls, replies):
    require(
        {p.name for p in folder.glob("[0-9]*.json")}
        == {f"{i + 1}.json" for i in range(len(calls))}
    )
    for n, call in enumerate(calls, 1):
        require(
            trial.sessions._receipt(
                call, h.get(folder / f"{n}.json"), reader.options(replies, n), n
            )
        )
        call[0]["attempt"] = n
    return [row for row, _, _ in calls]


def session(folder, inputs, *, audit):
    result = trial.execute(
        folder,
        inputs,
        audit=audit,
        reader_path=Path(reader.__file__).resolve(),
        verify=receipts,
    )
    calls = result["calls"]
    if not result["issue"] and not (
        len(calls) == 2
        and all(c["ok"] for c in calls)
        and calls[0]["end"] < calls[1]["batch"]
    ):
        result["issue"] = "sequence"
    return result


def recover(base):
    jobs, packets, lock = prepare()
    require(
        lock == LOCK and {f.name for f in base.iterdir() if f.is_dir()} == set(jobs)
    )
    return {k: session(base / k, packets[k], audit=True) for k in jobs}
