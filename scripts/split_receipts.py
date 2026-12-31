"""R360. Split the two alternate catalog receipts and repeat the high and low controls."""

import json
from random import Random

from scripts import joint_receipts_result as previous

s, h, need = previous.s, previous.h, previous.need
base, p = s.base, s.p
CASE = s.CASE
SEED = 202612360
DOC = s.DOC.with_name("SPLIT_RECEIPTS_PLAN.json")
FOLDER = "split360"
DIGEST = "8c4dd178c2c6fed649fbe9266a38dedebf5ccbd0b722f2a090c0f405577fca0f"
OMIT = {"N": [3, 13], "E": [13], "L": [3], "A": []}


def schedule():
    rng = Random(SEED)
    blocks = []
    for half in range(2):
        order = rng.sample(list(OMIT), 4)
        for i in range(4):
            blocks.extend(
                [[CASE, a + str(half * 4 + i + 1)] for a in order[i:] + order[:i]]
            )
    return p.intake.layout.numbered(blocks)


def panels(text):
    head, raw = text.rsplit("\n", 1)
    packet = json.loads(raw)
    ids = [x["号"] for x in packet["查询"]]
    need(13 in ids and 3 in ids and 14 not in ids and ids == sorted(set(ids)))
    out = {}
    for a, removed in OMIT.items():
        rows = [x for x in packet["查询"] if x["号"] not in removed]
        out[a] = head + "\n" + h.encode({**packet, "查询": rows})
    need(out["A"] == text)
    return out


def prepare(root):
    need(previous.verified()["scores"]["advance"])
    spec, task = s.prepare(root)
    need(spec == s.verified())
    olds = {}
    for j, (_, name) in task.jobs.items():
        need(olds.setdefault(name[0], task.prompts[j]) == task.prompts[j])
    texts = panels(olds["A"])
    need(olds["N"] == texts["N"])
    ids = {}
    for a, text in texts.items():
        h.safe(text)
        need(not p.inp.LEAK.search(text))
        data = json.loads(text.rsplit("\n", 1)[1])
        ids[a] = p.inp.choices(data["查询"]) + [x["号"] for x in data["附表"]]
        need(ids[a] == [n for n in spec["usable"]["A"] if n not in OMIT[a]])
    plan = schedule()
    block = base.build(plan, texts, ids)
    return {
        "previous": previous.DIGEST,
        "version": spec["version"],
        "seed": SEED,
        "jobs": {"all": plan},
        "seals": {"all": block.seal()},
        "usable": ids,
        "sizes": {a: len(t) for a, t in texts.items()},
        "prompts": {a: h.digest(t) for a, t in texts.items()},
    }, block


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["previous"] == previous.DIGEST)
    old = s.verified()
    need(plan["seed"] == SEED and plan["jobs"] == {"all": schedule()})
    need(plan["version"] == old["version"])
    need(
        all(
            plan["seals"]["all"][k] == old["seals"]["all"][k]
            for k in ("shape", "model", "effort")
        )
    )
    for a in "AN":
        need(
            plan["usable"][a] == old["usable"][a]
            and plan["sizes"][a] == old["sizes"][a]
        )
    return plan


def execute(root, stage="all", *, run=False):
    parent = root / FOLDER
    need(stage == "all" and (not run or not parent.exists()))
    plan, task = prepare(root)
    need(plan == verified())
    block, _ = p.intake.run.read(task, parent / stage, run)
    base.refs_from(block, stage, plan, CASE)
    need(sum(x.stat().st_size for x in parent.rglob("*") if x.is_file()) < 64 * 1024**2)
    return block
