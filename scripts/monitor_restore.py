"""R222 paired, blinded retrieval with optional equality feedback and replay audit."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from random import Random

from scripts import checkout_resource_sessions as sessions
from scripts import harness_session as h
from triage import monitor_restore_reader as reader

ROOT = Path(__file__).resolve().parents[1] / "docs"
GRID = ROOT / "MONITOR_RESTORE_GRID.json"
SEED = 2026123222
SHAPE = h.schema(
    verified="integer", count_min="integer", rank_min="integer", check_scope="boolean"
)
PROMPT = """你在交接线上前端故障。工单是一次监控摘要，日志可能跨实例或跨时间。日志已做预览压缩。需要把交接里“至少多少条已核实完成记录无法同时计入工单摘要”这一项尽可能恢复到完整归档能证明的水平。
统计器对当前已展开的行去重、排除冲突，给出 verified 已核实的业务完成数，count_min 由数量约束得到的最低缺口，rank_min 由耗时分位约束得到的最低缺口。两项可能重叠，任一大于 0 就要核对范围，均为 0 只代表证据不足。slow 按耗时至少 180 ms 计。
可调用 archive.receipt 用菜单编号 issued 补回一页，再看已补各页与其余预览合并后的统计。最多两次，可以不查，失败和重复也消耗一次。目标是尽量保全两项下限，若同样有效则尽量少补、节省参考 token。每页的可见行统计不等于去重业务数。
菜单每行依次为编号、到达批次、补回代价、原行数、预览行数、预览完成行、其中慢行、5xx 行、含耗时下单行。未压缩页已计入。"""
END = "只报当前实际证据的 verified、count_min、rank_min 和是否需要核对范围 check_scope，不推测未展开内容。"
EXTRA = "本地校验器附带 same，表示当前两项下限均与完整原件一致。"
LOCK = "1c46a6aa6edfa404e529fb38493cc43661d51cd7b31c661458b51de54c8dee07"


def require(flag):
    if not flag:
        raise ValueError("inconsistent monitor restoration trial")


def archive():
    items = h.get(GRID)
    require(
        h.digest(items)
        == "ceb37040d9205169e51303fead84aeef8cf4eb544f0028d67c6f4ee02092f749"
    )
    return items


def prompt_input(case, arm):
    require(arm in ("N", "G"))
    pages = case["pages"]
    batch = {v: i for i, v in enumerate(sorted({r[1] for r in pages}), 1)}
    menu = [[i, batch[row[1]], *row[2:]] for i, row in enumerate(pages, 1)]
    states = case["states"]
    require(len(states) == 1 << len(pages))
    replies = []
    for state in states:
        item = dict(zip(("verified", "count_min", "rank_min"), state, strict=True))
        if arm == "G":
            item["same"] = state[1:] == states[-1][1:]
        replies.append(h.encode(item))
    prompt = "\n".join(
        [
            PROMPT,
            "工单 " + h.encode(case["ticket"]),
            "菜单 " + h.encode(menu),
            *([EXTRA] if arm == "G" else []),
            "当前统计 " + replies[0],
            END,
        ]
    )
    packet = {
        "input": {"model": h.EXECUTOR, "effort": "high", "prompt": prompt},
        "schema": SHAPE,
        "replies": replies,
    }
    h.safe(h.encode(packet))
    return packet


def prepare():
    return design(archive(), SEED)


def design(items, seed):
    rng = Random(seed)
    order = list(items)
    rng.shuffle(order)
    jobs = [(k, arm) for k in order for arm in rng.sample(["N", "G"], 2)]
    slots = {f"{i:03}": [c, a] for i, (c, a) in enumerate(jobs, 1)}
    packets = {k: prompt_input(items[c], a) for k, (c, a) in slots.items()}
    return slots, packets, h.digest([slots, packets, reader.protocol().TOOL])


def command(folder, reader_path=None):
    cmd = h.arguments(folder, h.EXECUTOR, True)
    old, new = [
        json.dumps(path.as_posix())
        for path in (h.READER, reader_path or Path(reader.__file__).resolve())
    ]
    places = [
        i
        for i, arg in enumerate(cmd)
        if arg and arg.startswith("mcp_servers.archive.args=")
    ]
    require(len(places) == 1 and cmd[places[0]].count(old) == 1)
    cmd[places[0]] = cmd[places[0]].replace(old, new)
    return cmd


def receipts(folder, calls, replies):
    require(
        {p.name for p in folder.glob("[0-9]*.json")}
        == {f"{i + 1}.json" for i in range(len(calls))}
    )
    mask = 0
    pending = list(calls)
    for attempt in range(1, len(calls) + 1):
        log = h.get(folder / f"{attempt}.json")
        first_end = min(row["end"] for row, _, _ in pending)
        pages = reader.options(replies, mask)
        for i, call in enumerate(pending):
            if call[0]["start"] < first_end and sessions._receipt(
                call, log, pages, attempt
            ):
                row = pending.pop(i)[0]
                row["attempt"] = attempt
                if row["ok"]:
                    mask |= 1 << (row["issued"] - 1)
                break
        else:
            raise ValueError("unmatched return or wrong cumulative evidence")
    return [row for row, _, _ in calls]


def checked_answer(value):
    require(value.keys() == SHAPE["properties"].keys())
    require(
        all(
            type(value[k]) is int and 0 <= value[k] <= 10**6
            for k in ("verified", "count_min", "rank_min")
        )
    )
    require(type(value["check_scope"]) is bool)
    return [value[k] for k in SHAPE["properties"]]


def session(folder, packet, *, audit):
    return execute(folder, packet, audit=audit, reader_path=None, verify=receipts)


def execute(folder, packet, *, audit, reader_path, verify):
    require(
        packet["input"]["model"] == h.EXECUTOR == "gpt-6.2-sol"
        and packet["input"]["effort"] == "high"
    )
    require(type(audit) is bool and packet["schema"] == SHAPE)
    folder = folder.resolve()
    cmd = command(folder, reader_path)
    if not audit:
        require(not folder.exists())
        sessions._run(folder, packet, cmd)
    require(not (folder / "library.json").exists())
    require(
        all(
            h.digest(h.get(folder / (k + ".json"))) == h.digest(v)
            for k, v in packet.items()
        )
    )
    log = h.get(folder / "exit.json")
    require(log["args"] == h.digest(cmd))
    raw = (folder / "events.jsonl").read_bytes()
    result = {
        "events": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
        "calls": [],
        "usage": None,
        "issue": "exit",
        "answer": None,
    }
    if log["status"] != 0:
        if log["status"] == "timeout":
            result["issue"] = "timeout"
        return result
    try:
        result["issue"] = "events"
        events = [json.loads(line) for line in raw.splitlines()]
        result["usage"] = sessions._usage(events, log["elapsed"])
        calls, final = sessions._turn(events)
        result["issue"] = "receipts"
        result["calls"] = verify(folder, calls, packet["replies"])
        if len(calls) > 2:
            result["issue"] = "budget"
            return result
        result["issue"] = "answer"
        result["answer"] = checked_answer(json.loads(final))
        result["issue"] = ""
    except sessions._MALFORMED + (FileNotFoundError,):
        pass
    return result
