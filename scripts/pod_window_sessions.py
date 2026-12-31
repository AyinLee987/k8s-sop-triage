"""R362. Restore numeric Pod evidence with a same-order availability-only control."""

import json
from random import Random

from scripts import pod_window as source

p, h, need, r = source.p, source.h, source.need, source.r
DOC = source.DOC.with_name("POD_WINDOW_PLAN.json")
DIGEST = "2c0c4bf423772cbebacafd82ab2ff1332e84b37fd360f3b7de4922176b76268d"
SEED = 202612362
FOLDER = "pod362"
BASE = 201
NOTE = "另附原工单里的 Pod 窗口 CPU 统计，行号从 201 起，同样可以引用。每行给出服务名和是否有有效读数。若提供数字，分别为该 Pod 被限流的周期数、统计到的周期总数。空值是未提供。各计数采样端点可能不同，不一定与探针同窗。周期数不表示请求延迟，也不区分容器。"


def gate(records, truth):
    cpu = {(k, s) for k, t in truth.items() for s, m in t.items() if m == "cpu"}
    found, extras = [], []
    for k, meta in records.items():
        for row in meta["rows"]:
            s = row["service"]
            if row["bound"] and row["hits"] and row["periods"] >= row["hits"] > 0:
                if (k, s) in cpu:
                    found.append([k, s])
                elif s not in truth[k]:
                    extras.append([k, s])
    clear = not any(m["counter_marker"] for m in records.values())
    return {
        "covered": found,
        "other_positive": extras,
        "clear": clear,
        "proceed": bool(
            len(cpu) == 4 and set(map(tuple, found)) == cpu and extras and clear
        ),
    }


def order(keys):
    rng = Random(SEED)
    names = sorted(keys)
    first = {k: rng.sample("LPW", 3) for k in names}
    rows = []
    for rep in "12":
        rng.shuffle(names)
        for k in names:
            seq = first[k]
            rows.extend([k, a + rep] for a in (seq if rep == "1" else seq[::-1]))
    return p.intake.layout.numbered(rows)


def supplement(text, rows, arm):
    need(arm in ("P", "W"))
    before, original = text.rsplit("\n", 1)
    pack = json.loads(original)
    need(before == r.s.ASK + "\n" + p.NOTE and original == h.encode(pack))
    panel = []
    for idx, x in enumerate(rows, BASE):
        valid = x["periods"] is not None
        need(valid == (x["hits"] is not None) and (not valid or x["periods"] > 0))
        panel.append(
            {
                "号": idx,
                "service": x["service"],
                "有效读数": valid,
                "被限周期": x["hits"] if arm == "W" else None,
                "统计周期": x["periods"] if arm == "W" else None,
            }
        )
    out = before + "\n" + NOTE + "\n" + h.encode({**pack, "Pod附表": panel})
    h.safe(out)
    need(not p.inp.LEAK.search(out))
    return out


def prepare(root):
    records = source.verified()
    rule = gate(records, r.s.labels(records))
    need(rule["proceed"])
    late = source.replay(root)
    earlier = r.verified()
    jobs = order(records)
    texts, usable = {}, {}
    for k, v in records.items():
        l = late[k]
        need(p.s.audit.audit.log.checksum(l) == v["late"])
        ids = r.s.usable(earlier["full"][k], "C")
        need(max(ids) < BASE)
        extended = ids + list(range(BASE, BASE + len(v["rows"])))
        usable[k] = {"L": ids, "P": extended, "W": extended}
        texts[k] = {"L": l, **{a: supplement(l, v["rows"], a) for a in "PW"}}
    prompts = {j: texts[k][code[0]] for j, (k, code) in jobs.items()}

    def inspect(j, result):
        k, code = jobs[j]
        return p.intake.mark(result, usable[k][code[0]])

    task = p.intake.layout.Stage(h.EXECUTOR, p.intake.SHAPE, jobs, prompts, inspect)
    seal = task.seal()
    need(
        len(prompts) == 66
        and all(seal[a] == earlier["seal"][a] for a in ("shape", "model", "effort"))
    )
    return {
        "source": source.DIGEST,
        "gate": rule,
        "seed": SEED,
        "version": r.s.engine.VERSION,
        "jobs": jobs,
        "seal": seal,
        "usable": usable,
        "sizes": {j: len(t) for j, t in prompts.items()},
    }, task


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["source"] == source.DIGEST)
    data = source.verified()
    need(plan["gate"] == gate(data, r.s.labels(data)) and plan["gate"]["proceed"])
    need(
        plan["jobs"] == order(data)
        and plan["seed"] == SEED
        and plan["version"] == r.s.engine.VERSION
    )
    need(plan["seal"]["model"] == "gpt-6.2-sol" and plan["seal"]["effort"] == "high")
    return plan


def votes(block, plan):
    pages = {k: {"read": {"usable": d["W"]}} for k, d in plan["usable"].items()}
    choices = p.intake.values(block, plan["jobs"], plan["seal"], pages, "read")
    refs = {k: {} for k in choices}
    for (k, code), value in p.intake.feedback.marks(block["part"]):
        if value is not None:
            need(set(value["refs"].values()) <= set(plan["usable"][k][code[0]]))
        refs[k][code] = value["refs"] if value is not None else None
    need(all(set(row) == {a + b for a in "LPW" for b in "12"} for row in refs.values()))
    return choices, refs


def execute(root, stage, *, run=False):
    folder = root / FOLDER
    need(stage == "all" and (not run or not folder.exists()))
    plan, task = prepare(root)
    need(plan == verified())
    block, _ = p.intake.run.read(task, folder / stage, run)
    votes(block, plan)
    need(sum(x.stat().st_size for x in folder.rglob("*") if x.is_file()) < 64 * 1024**2)
    return block
