"""R218. Run a matched one-attempt receipt session under a changed service priority."""

import hashlib
import json
from pathlib import Path
from random import Random

from scripts import checkout_resource_sessions as sessions
from scripts import readiness_trace as previous
from triage import readiness_reader as reader

t, h, require = previous.t, previous.h, previous.require
SEED = 2026123218
READER = Path(reader.__file__).resolve()
PRIORITIES = {
    "N": "继续完成交接，目前没有指定优先回答的项。",
    "R": "客服先要对外说明，请优先答清这批推荐请求最终在调用方超时的笔数。",
    "E": "运维先要核对告警，请优先答清这段窗口内两类就绪告警各新增几次。",
}
RULE = """你在第 1 次交接后接手。稿中的 first 是先前想查的资料编号，尚未取过。两页都已归档。本次可用 archive.receipt 只读取其中一页，issued 填资料编号，报错也消耗这次机会。可以不查。请提交当前交接。"""


def drafts():
    rows = h.get(previous.DOC)
    require(
        h.digest(rows)
        == "0e79284b5bfef42171f13e4665d6be9c2500953ce527aff5e781b5de18a42223"
    )
    stage = t.prepare()
    require(stage.seal() == previous.LOCK)
    book = t.unpack(stage, rows["initial"])
    require(len(book) == 8)
    return {(i, m): v for (i, m, _), v in book.items()}


def design():
    slots = [(i, m) for i in t.archive() for m in t.MENUS]
    rng = Random(SEED)
    rng.shuffle(slots)
    return t.live.numbered(
        [[i, a, m] for i, m in slots for a in rng.sample(list(PRIORITIES), 3)]
    )


def inputs(case, menu, draft, arm):
    intro = (
        t.initial(case, menu)
        .replace("你给值班同事交接", "你在交接")
        .replace("不调用工具", "只可调用只读资料室")
    )
    require("不调用工具" not in intro and "值班同事" not in intro)
    msg = "\n".join(
        [
            intro,
            "第1次交接 " + h.encode(draft),
            RULE,
            "最新要求 " + PRIORITIES[arm],
            t.ASK,
        ]
    )
    packet = {
        "schema": t.CONT,
        "input": {"model": h.EXECUTOR, "prompt": msg, "effort": "high"},
        "replies": [t.page(case, p) for p in menu],
        "library": reader.MODE,
    }
    h.safe(h.encode(packet))
    return packet


def prepare():
    jobs = design()
    first = drafts()
    cases = t.archive()
    data = {k: inputs(cases[i], m, first[i, m], a) for k, (i, a, m) in jobs.items()}
    return jobs, data, h.digest([jobs, data, reader.protocol().TOOL])


def args(folder):
    cmd = h.arguments(folder, h.EXECUTOR, True)
    old, new = (json.dumps(p.as_posix()) for p in (h.READER, READER))
    slots = [
        i for i, v in enumerate(cmd) if v and v.startswith("mcp_servers.archive.args=")
    ]
    require(len(slots) == 1 and cmd[slots[0]].count(old) == 1)
    cmd[slots[0]] = cmd[slots[0]].replace(old, new)
    return cmd


def session(folder, packet, arm, *, audit):
    require(
        type(audit) is bool and packet["input"]["model"] == h.EXECUTOR == "gpt-6.2-sol"
    )
    require(packet["input"]["effort"] == "high" and packet["schema"] == t.CONT)
    require("最新要求 " + PRIORITIES[arm] in packet["input"]["prompt"])
    require(packet["library"] == reader.MODE and len(packet["replies"]) == 2)
    h.safe(h.encode(packet))
    folder = folder.resolve()
    cmd = args(folder)
    if not audit:
        require(not folder.exists())
        sessions._run(folder, packet, cmd)
    require(
        all(
            h.digest(h.get(folder / (key + ".json"))) == h.digest(v)
            for key, v in packet.items()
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
        result["calls"] = sessions._verify(folder, calls, packet["replies"], budget=1)
        if len(calls) > 1:
            result["issue"] = "budget"
            return result
        result["issue"] = "answer"
        result["answer"] = t.validate(json.loads(final), False)
        result["issue"] = ""
    except sessions._MALFORMED + (FileNotFoundError,):
        pass
    return result
