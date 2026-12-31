"""R411. Obtain one independent reread per service change, with no access to judgments."""

import re
from random import Random

from scripts import queue_score as queue
from scripts import ticket_audit as prior
from scripts import ticket_transfer_run as pilot

h, need, s = prior.h, prior.need, queue.s
DOC = prior.DOC.with_name("DISPATCH_REREAD.json")
DIGEST = "03604649fdb07f45a7bc2bce960492fe85034f5ad6c052a31258f40c4cc78fdf"
SEED = 202701411
FOLDER = "skip411"


def selected():
    pages = s.inputs()
    plan = s.verified()
    sealed = h.get(queue.DOC)
    need(h.digest(sealed) == queue.DIGEST and sealed["source"] == s.DIGEST)
    raw = sealed["last"]
    need(raw["seal"] == plan["continuation"] and raw["jobs"] == plan["order"])
    initial, _ = s.selection(pages, plan["first"])
    names = next(iter(pages.values()))["services"]
    replies = s.unpack(
        raw, names, [(k, a) for k, v in initial.items() if v for a in s.BRANCHES], False
    )
    shop = {
        k: pages[k]
        for k, v in initial.items()
        if v
        and (k, "extra") in replies
        and v["service"] != replies[k, "extra"]["service"]
    }
    tickets = pilot.pages()
    rail = {
        k: tickets[k]
        for k, v in pilot.verified()[0].items()
        if v["first"] and v["extra"] and v["first"]["service"] != v["extra"]["service"]
    }
    need(len(shop) == 25 and len(rail) == 5 and shop.keys().isdisjoint(rail))
    return {"R329": shop, "R386": rail}


def prompt(batch, page):
    intro = (
        s.COMMON.split("service 必须")[0]
        .strip()
        .replace("在候选服务中选一个最值得优先排查的服务，", "")
    )
    if batch == "R386":
        intro = intro.replace("在线商店", "在线购票系统")
    else:
        need(batch == "R329")
    trace = "追踪" + s.NEXT.split("若有追踪，")[1]
    body = {"工单": s.public(page), "回包": page["trace"]}
    text = "\n".join((intro, trace, prior.COMMON, h.encode(body)))
    need(
        not re.search(
            r"(?i)re2(ob|tt)_|[qt][0-9]{3}\b|[.]parquet|root_cause|inject_time|首次登记|service 必须|dispatch|priority",
            text,
        )
    )
    h.safe(text)
    return text


def build(groups, seed):
    pages = {k: v for data in groups.values() for k, v in data.items()}
    texts = {k: prompt(g, p) for g, data in groups.items() for k, p in data.items()}
    keys = sorted(pages)
    need(len(keys) == sum(map(len, groups.values())) and keys)
    Random(seed).shuffle(keys)
    jobs = prior.session.layout.numbered([[k, "P"] for k in keys])
    tasks = {
        j: prior.task(j, item, pages[item[0]]["services"], texts[item[0]])
        for j, item in jobs.items()
    }
    plan = {
        "seed": seed,
        "version": prior.t.base.VERSION,
        "names": sorted({x for v in pages.values() for x in v["services"]}),
        "jobs": jobs,
        "seal": {j: t.seal() for j, t in tasks.items()},
    }
    return plan, tasks


def prepare():
    pages = selected()
    plans, tasks = {}, {}
    for i, stage in enumerate(("one", "two")):
        plans[stage], tasks[stage] = build(pages, SEED + i)
    return {
        "sources": [s.INPUT, s.DIGEST, queue.DIGEST, pilot.t.DIGEST, pilot.DIGEST],
        "groups": {g: sorted(data) for g, data in pages.items()},
        "stages": plans,
    }, tasks


def collect():
    return prepare()[0]


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan == collect())
    return plan


def play(root, run=False, stage="one"):
    need(stage in ("one", "two"))
    if run and stage == "two":
        from scripts import dispatch_reread_result as report

        need(report.verified()["advance"])
    plan, tasks = prepare()
    need(h.digest(plan) == DIGEST and h.get(DOC) == plan)
    return prior.play_tasks(
        plan["stages"][stage], tasks[stage], root / (FOLDER + "-" + stage), run
    )
