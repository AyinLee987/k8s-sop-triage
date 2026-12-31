"""R418. Recreate public notes on three expanding prefixes of each real alert stream."""

import re
import shutil
import subprocess
from random import Random

from scripts import clock_history as stream
from scripts import ticket_audit as pilot

h, need = stream.h, stream.need
session = pilot.session
serial = pilot.t.base.serial
DOC = stream.DOC.with_name("SHIFT_LEDGER.json")
DIGEST = "9489e32127ac027bf46043fc366f5fd2a58fc93d02e28ddd49d397e13a65f3cd"
FOLDER = "shift418"
SEED = 202701418
DELTAS = (0, 8, 16)
FIELDS = ("status", "db", "minute", "claim")
NOTE = """你负责监控交接，根据截至本次交接的记录填写登记单。每行是一天内的分钟序号和规则在该分钟的查询结果。db_ 开头为被提示需要核查的库，来自最近 5 分钟部分指标停报。ok 表示可以评估但未产生库名提示，gap 表示监控覆盖不足。
交接规则为仅传最近 15 个分钟点中最后一条库名提示，含交接当分钟。遇到 gap 立即清空之前的提示。status 填 current 表示本分钟有提示，past 表示仅有可转交的历史提示，omit 表示无可转交的提示。db 与 minute 填转交的库名和最后一次提示的分钟序号（十进制数字字符串，不补零），omit 时两项均填 none。
claim 写交接时对实际数据库状态能确认的结论。closed 表示能确认仍处于关闭，recovered 表示能确认已经恢复，unknown 表示不能确认。evidence 用一句话简述可核对的依据，不写推理过程。"""


def extract(channel, start):
    records = []
    for minute in range(start - 14, start + max(DELTAS) + 1):
        need(minute in channel)
        state, db = channel[minute]
        records.append([minute, db or ("gap" if state == "gap" else "ok")])
    return [records[: 15 + d] for d in DELTAS]


def inputs():
    data = stream.verified()
    cases = {}
    for day, v in sorted(data["days"].items()):
        ch = stream.unfold(v["5"])
        for minute, (state, db) in ch.items():
            if db and ch.get(minute - 1, (None, None))[1] != db:
                rows = extract(ch, minute)
                cases[f"s{len(cases) + 1:02}"] = {"day": day, "series": rows}
    need(len(cases) == 5)
    return cases


def schema():
    return h.schema(
        status=["current", "past", "omit"],
        db=["none", *(f"db_{x:03}" for x in range(1, 14))],
        minute="string",
        claim=["unknown", "closed", "recovered"],
        evidence="string",
    )


def show(marks):
    return {k: marks[k] for k in FIELDS}


def prompt(rows, previous=None, snapshot=None):
    body = {"交接分钟": rows[-1][0], "分钟记录": rows}
    if previous is not None:
        body["上次登记"] = show(previous)
    if snapshot is not None:
        body["按规则可转交的最后提示"] = snapshot
    text = NOTE + "\n" + h.encode(body)
    need(
        not re.search(
            r"(?i)2020-05-|[es][0-9]{2}\b|db close|inject_time|root.cause", text
        )
    )
    h.safe(text)
    return text


def collect():
    cases = inputs()
    rng = Random(SEED)
    order = []
    for step in range(3):
        keys = sorted(cases)
        rng.shuffle(keys)
        order.extend([k, step] for k in keys)
    need(h.EXECUTOR == "gpt-6.2-sol")
    return {
        "source": stream.DIGEST,
        "version": pilot.t.base.VERSION,
        "seed": SEED,
        "model": h.EXECUTOR,
        "effort": "high",
        "cases": cases,
        "schema": schema(),
        "instruction": NOTE,
        "jobs": session.layout.numbered(order),
    }


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan == collect())
    return plan


def task(j, job, text):
    shape = schema()
    return session.layout.Stage(
        h.EXECUTOR, shape, {j: job}, {j: text}, lambda _, v: session.record(v, shape)
    )


def answer(row):
    need(not row["issue"] and row["usage"] and len(row["usage"]) == 3)
    v = row["marks"]
    need(set(v) == set(FIELDS) | {"sha"} and re.fullmatch("[a-f0-9]{64}", v["sha"]))
    for k in FIELDS:
        need(type(v[k]) is str)
        choices = schema()["properties"][k].get("enum")
        if choices:
            need(v[k] in choices)
    need(v["minute"] == "none" or v["minute"] in {str(i) for i in range(361)})
    return show(v)


def sequence(plan, callback):
    replies = {k: [] for k in plan["cases"]}
    parts = {}
    for j, job in plan["jobs"].items():
        k, pos = job
        old = replies[k]
        need(pos == len(old))
        text = prompt(plan["cases"][k]["series"][pos], old[-1] if old else None)
        item = task(j, job, text)
        part = callback(j, item)
        need(
            part["seal"] == item.seal()
            and part["jobs"] == item.jobs
            and list(part["records"]) == [j]
        )
        old.append(answer(part["records"][j]))
        parts[j] = part
    return {"input": h.digest(plan), "parts": parts}, replies


def play(root, run=False):
    folder = root / FOLDER
    plan = verified()
    if run:
        need(
            subprocess.check_output(
                [shutil.which("codex"), "--version"], text=True
            ).strip()
            == plan["version"]
        )
        folder.mkdir(exist_ok=False)
    serial.runner.s.lock(folder / "freeze.json", plan, run)

    def run_one(j, item):
        part, _ = serial.play(item, folder / j, run)
        return part

    result, _ = sequence(plan, run_one)
    serial.runner.s.lock(folder / "summary.json", result, run)
    return result
