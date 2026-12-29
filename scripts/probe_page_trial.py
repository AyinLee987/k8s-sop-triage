"""R214. Two optional archive pages. Match the R213 draft across format and menu order."""

import hashlib
import json
from random import Random

from scripts import checkout_resource_sessions as sessions
from scripts import checkout_resource_tasks as orders
from scripts import probe_turn_score as old
from triage import harness_reader

t, h, require = old.trial, old.h, old.require
SEED = 2026123214
MENUS = ("PO", "OP")
ARMS = ("G", "C")
TITLE = {
    "P": "本窗开始时的六服务探针累计计数",
    "O": "本窗两路逐笔加购、下单与支付通过时间",
}
RULE = """你在接手。旧稿只看到原表和业务数据。资料室另有以下两页原始读数，可按需调用 archive.receipt，issued 填页码。最多两次，每次一页，报错或重复也占次数，可以不查。若查多页，请先看回包再决定下一步。请独立给出最终交接。"""
BASE = t.CONTEXT.replace("不使用工具，也不执行", "仅可使用只读资料室，不执行")
SHORT = t.OUTPUT[: t.OUTPUT.index("slow ")] + t.OUTPUT[t.OUTPUT.index("alpha、") :]
SHAPES = {"G": h.schema(alpha=t.LANE, beta=t.LANE), "C": t.DRAFT}


def design():
    rng = Random(SEED)
    windows = list(t.design())
    rng.shuffle(windows)
    jobs = []
    for i in windows:
        batch = [[i, a, m] for a in ARMS for m in MENUS]
        rng.shuffle(batch)
        jobs.extend(batch)
    return t.live.numbered(jobs)


def materials():
    initial = t.prepare()
    drafts = old.papers(h.get(old.DOC)["draft"], initial)
    obs = t.snap.archive()
    windows = t.snap.source.read(t.snap.source.SOURCE)["windows"]
    records = {}
    for i, draft in drafts.items():
        lanes, _, names = t.aliases(i)
        page = t.prompt(i, obs[i - 2], "R", draft)
        prefix, r = page.split("\n" + t.AUDIT + "\n")
        require(prefix.startswith(t.CONTEXT) and r.endswith("\n" + t.OUTPUT))
        prior, probe = r.removesuffix("\n" + t.OUTPUT).split("\n附页 ")
        body = BASE + prefix.removeprefix(t.CONTEXT) + "\n" + prior
        details = []
        for lane in lanes:
            table = orders.order_table(windows[i - 1], lane)
            lo = sum(v[-1] == "slow" for v in table)
            hi = lo + sum(v[-1] == "unknown" for v in table)
            require([lo, hi] == obs[i - 2][0][lane])
            details.append(orders.order_text(names[lane][0] + "路", table))
        pages = {"O": "\n\n".join(details), "P": probe}
        require(all(0 < len(v) <= harness_reader.LIMIT for v in pages.values()))
        h.safe(h.encode(pages))
        records[i] = (body, pages)
    return records


def inputs(record, arm, menu):
    require(arm in ARMS and menu in MENUS)
    body, pages = record
    labels = [f"{n} {TITLE[k]}" for n, k in enumerate(menu, 1)]
    prompt = "\n".join([body, RULE, *labels, SHORT if arm == "G" else t.OUTPUT])
    h.safe(prompt)
    return {
        "schema": SHAPES[arm],
        "input": {"prompt": prompt, "model": h.EDITOR, "effort": "high"},
        "replies": [pages[k] for k in menu],
    }


def prepare():
    records = materials()
    jobs = design()
    data = {k: inputs(records[i], a, m) for k, (i, a, m) in jobs.items()}
    return jobs, data, h.digest([jobs, data])


def validate(result, arm):
    require(type(result) is dict and result.keys() == set(SHAPES[arm]["required"]))
    t.validate({"slow": [-1] * 6, **result}, False)
    return result


def session(folder, packet, arm, *, audit):
    require(
        type(audit) is bool and packet["input"]["model"] == h.EDITOR == "gpt-6.3-astra"
    )
    require(packet["schema"] == SHAPES[arm] and packet["input"]["effort"] == "high")
    require(
        len(packet["replies"]) == 2
        and all(
            type(v) is str and 0 < len(v) <= harness_reader.LIMIT
            for v in packet["replies"]
        )
    )
    h.safe(h.encode(packet))
    folder = folder.resolve()
    cmd = h.arguments(folder, h.EDITOR, True)
    if not audit:
        require(not folder.exists())
        sessions._run(folder, packet, cmd)
    require(
        not (folder / "library.json").exists()
        and all(h.get(folder / (key + ".json")) == v for key, v in packet.items())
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
        result["calls"] = sessions._verify(folder, calls, packet["replies"])
        if len(calls) > 2:
            result["issue"] = "budget"
            return result
        result["issue"] = "answer"
        result["answer"] = validate(json.loads(final), arm)
        result["issue"] = ""
    except sessions._MALFORMED + (FileNotFoundError,):
        pass
    return result
