"""R375. Two time cuts of the same eleven real investigations, without diagnoses."""

import json
from random import Random

from scripts import early_owner as task
from scripts import pod_window as old

h, need = task.h, task.need
SEED = 202612375
FOLDER = "delta375"
DOC = task.DOC.with_name("DISPATCH_INPUT.json")
DIGEST = "926147f9a8bfde8ac7e4f7c07d38e6297f8e6ed337d58a44c84439e83f40c358"


def materials(root):
    early = old.p.verified()
    late = old.r.verified()["full"]
    windows = old.verified()
    receipts = old.replay(root)
    need(early.keys() == late.keys() == windows.keys() == receipts.keys())
    need(len(early) == 11 and not set(early).intersection(task.CASES))
    docs = {}
    meta = {}
    for scene in sorted(early):
        start, end = early[scene], late[scene]
        packet = json.loads(receipts[scene].rsplit("\n", 1)[1])
        ticket, logs, panel = (packet[k] for k in ("工单", "查询", "附表"))
        need(
            start["available"]
            and start["opened_after_ms"] >= 0
            and not start["overlap"]
        )
        cut = start["kept"]
        need(cut < len(logs) == end["kept"] == start["total"])
        need(h.digest([ticket, logs[:cut]]) == start["delivered"])
        need(h.digest([ticket, logs]) == end["delivered"])
        need(
            old.p.s.audit.audit.log.checksum(receipts[scene]) == windows[scene]["late"]
        )
        need([r["号"] for r in logs] == list(range(1, len(logs) + 1)))
        need([r["号"] for r in panel] == list(range(101, 101 + start["rows"])))
        counters = [
            {
                "号": j,
                "service": v["service"],
                "有效读数": v["periods"] is not None,
                "被限周期": v["hits"],
                "统计周期": v["periods"],
            }
            for j, v in enumerate(windows[scene]["rows"], 201)
        ]
        base = {
            "工单": ticket,
            "工具查询": logs[:cut],
            "Pod计数说明": task.supplement.NOTE,
            "Pod计数": counters,
            "存活说明": old.p.NOTE,
            "存活记录": panel,
        }
        pages = {"base": base, "extra": {"后续工具查询": logs[cut:]}}
        docs[scene] = pages
        ids = [0] + old.r.s.usable(start, "C") + [r["号"] for r in counters]
        add = [n for n in end["usable"] if n > cut]
        need([n for n in end["usable"] if n <= cut] == start["usable"])
        need(len(ids) == len(set(ids)) and set(ids).isdisjoint(add))
        meta[scene] = {
            "cut": cut,
            "total": len(logs),
            "usable": ids,
            "add": add,
            "payload": h.digest(pages),
            "base": h.digest(base),
        }
    return docs, meta


def stage(docs, meta, prior=None):
    jobs = [
        [s, arm, i]
        for s in sorted(docs)
        for i in (1, 2)
        if prior is None or (s, i) in prior
        for arm in (["first"] if prior is None else ["A", "B"])
    ]
    Random(SEED + (prior is not None)).shuffle(jobs)
    jobs = task.q.t.numbered(jobs)
    inputs = {}
    params = {}
    for j, (s, a, i) in jobs.items():
        first = None if prior is None else prior[s, i]
        inputs[j] = task.project(docs[s], first, a if prior is not None else None)
        params[j] = (meta[s]["usable"] + (meta[s]["add"] if a == "B" else []), first)
    return task.q.t.Stage(
        h.EXECUTOR,
        task.INITIAL if prior is None else task.REVIEW,
        jobs,
        inputs,
        lambda j, value: task.mark(value, *params[j]),
    )


def seal(meta, t):
    need(h.EXECUTOR == "gpt-6.2-sol" and len(t.jobs) == 22)
    return {
        "source": [old.p.DIGEST, old.r.DIGEST, old.DIGEST],
        "protocol": h.digest([task.TASK, task.AGAIN, task.INITIAL, task.REVIEW, SEED]),
        "meta": meta,
        "jobs": t.jobs,
        "seal": t.seal(),
    }


def freeze(root):
    docs, meta = materials(root)
    return seal(meta, stage(docs, meta))


def verified():
    plan = h.get(DOC)
    need(
        h.digest(plan) == DIGEST
        and plan["protocol"]
        == h.digest([task.TASK, task.AGAIN, task.INITIAL, task.REVIEW, SEED])
    )
    return plan


def initial(root, run=False):
    docs, meta = materials(root)
    first = stage(docs, meta)
    need(seal(meta, first) == verified())
    rows = task.play(root / FOLDER / "first", first, run)
    prior = {
        (s, i): rows[j]["marks"]["entries"]
        for j, (s, _, i) in first.jobs.items()
        if not rows[j]["issue"]
    }
    later = stage(docs, meta, prior)
    return {
        "input": DIGEST,
        "first": rows,
        "jobs": later.jobs,
        "seal": later.seal(),
    }, later
