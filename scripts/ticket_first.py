"""R405. Show only one minute of metric changes before any trace is requested."""

import re
from random import Random

from scripts import handoff_first as base
from scripts import ticket_prefix as prefix

h, need = base.h, base.need
DOC = prefix.DOC.with_name("TICKET_FIRST.json")
DIGEST = "1f2b2269c281fdda26a22def7ae0409e57cebf538133dbf0dd0b281c8c58f4d3"
SEED = 202701405
FOLDER = "ticket405-first"
INTRO, TRACE = base.INTRO.replace("在线商城", "在线购票系统").split("\ntrace 按")
TRACE = "trace 按" + TRACE


def prompt(names, page, trace=None, previous=None):
    need(page["eligible"])
    instructions = INTRO
    body = {
        "候选": names,
        "分界后累计秒数": {"60": {k: page[k] for k in ("samples", "metrics")}},
    }
    if trace is not None:
        instructions += "\n" + TRACE
        body["分界后累计秒数"]["60"]["trace"] = trace
    else:
        instructions += (
            "仅展示变化分数最高的20项，靠前可能只是受波及，未列出也不能排除。"
        )
    if previous is not None:
        need(
            trace is not None
            and previous["service"] in names
            and previous["dispatch"] in ("send", "hold")
        )
        body["补充追踪前的登记"] = {k: previous[k] for k in ("service", "dispatch")}
    text = "\n".join((instructions, base.ASK, h.encode(body)))
    need(
        not re.search(
            r"(?i)\bt\d{3}\b|re[123]tt_|\.parquet|root_cause|inject_time", text
        )
    )
    h.safe(text)
    return text


def build(d):
    names = d["services"]
    keys = sorted(k for k, v in d["pages"].items() if v["eligible"])
    need(keys)
    Random(SEED).shuffle(keys)
    jobs = base.session.layout.numbered([[k, "first"] for k in keys])
    prompts = {j: prompt(names, d["pages"][k]) for j, (k, _) in jobs.items()}
    task = base.stage(names, jobs, prompts)
    return {
        "source": prefix.DIGEST,
        "seed": SEED,
        "version": base.VERSION,
        "names": names,
        "jobs": jobs,
        "seal": task.seal(),
    }, task


def collect():
    return build(prefix.verified())[0]


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def play(root, run=False):
    plan, task = build(prefix.verified())
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    return {"input": DIGEST, "part": base.launch(plan, task, root / FOLDER, run)}
