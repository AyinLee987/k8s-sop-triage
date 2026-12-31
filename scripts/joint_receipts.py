"""R359. Hold all other observations fixed while removing two sets of catalog receipts."""

import json
from itertools import combinations
from random import Random

from scripts import log_index as base

p, h, c, need = base.p, base.h, base.c, base.need
CASE = "FL09"
TARGET = "productcatalogservice"
SEED = 202612359
FOLDER = "joint359"
DOC = base.DOC.with_name("JOINT_RECEIPTS_PLAN.json")
DIGEST = "972fa15dc99f467c0d38c77c8c69d9315a1668fcbf49ac78520983c1532196a4"
SOURCE = (3, 13, 14)
ARMS = "FABNK"


def contains(row):
    return any(TARGET in s.lower() for s in [row.get("参数", ""), *row["回包"]])


def control(rows, omit):
    eligible = set(p.inp.choices(rows)) - set(omit) - set(SOURCE)
    eligible = sorted(n for n in eligible if not contains(rows[n - 1]))

    def match(ids):
        a = [rows[n - 1] for n in SOURCE]
        b = [rows[n - 1] for n in ids]
        types = sum(x["工具"] != y["工具"] for x, y in zip(a, b, strict=True))
        chars = abs(sum(map(c.sizes, a)) - sum(map(c.sizes, b)))
        distance = sum(abs(x - y) for x, y in zip(SOURCE, ids, strict=True))
        return types, chars, distance, ids

    need(len(eligible) >= 3)
    types, chars, distance, ids = min(
        match(combo) for combo in combinations(eligible, 3)
    )
    return {
        "excluded_refs": sorted(omit),
        "eligible": eligible,
        "selected": list(ids),
        "different_type": types,
        "length_gap": chars,
        "distance": distance,
    }


def labels(archive):
    row = archive["refs"][CASE]
    selected = {j: list(v.values()) for j, v in row.items() if j[0] in "LC"}
    need(len(selected) == 8 and all(len(v) == 1 for v in selected.values()))
    need({r[0] for k, r in selected.items() if k[0] == "L"} == {14})
    need({r[0] for k, r in selected.items() if k[0] == "C"} == {3, 13})
    return {v[0] for v in selected.values()}


def originals(root):
    archive = base.prior.verified()
    plan, tasks = c.prepare(root)
    need(plan == c.verified())
    refs = labels(archive)
    old = {}
    for t in tasks.values():
        for j, (k, code) in t.jobs.items():
            if k == CASE and code[0] in "LC":
                need(old.setdefault(code[0], t.prompts[j]) == t.prompts[j])
    return old, refs


def stimuli(root):
    old, refs = originals(root)
    head, raw = old["L"].rsplit("\n", 1)
    packet = json.loads(raw)
    rows = packet["查询"]
    panel = packet["附表"]
    need([r["号"] for r in rows] == list(range(1, len(rows) + 1)))
    need([rows[i - 1]["工具"] for i in SOURCE] == ["events", "logs", "logs"])
    need(set(SOURCE) <= set(p.inp.choices(rows)))
    match = control(rows, refs)
    omitted = {
        "F": [],
        "A": [14],
        "B": [3, 13],
        "N": list(SOURCE),
        "K": match["selected"],
    }
    prompts, ids = {}, {}
    for a, numbers in omitted.items():
        keep = [row for row in rows if row["号"] not in numbers]
        text = head + "\n" + h.encode({**packet, "查询": keep})
        h.safe(text)
        need(not p.inp.LEAK.search(text))
        prompts[a] = text
        ids[a] = p.inp.choices(keep) + [x["号"] for x in panel]
    need(prompts["F"] == old["L"] and prompts["A"] == old["C"])
    markers = (
        "extra latency",
        "290ms",
        "scalingreplicaset",
        "productcatalogsvcaddr",
        "duration",
        "error",
        "timeout",
    )
    details = {}
    for n in (*SOURCE, *match["selected"]):
        row = rows[n - 1]
        details[str(n)] = {
            "tool": row["工具"],
            "chars": c.sizes(row),
            "named": contains(row),
            "markers": [w for w in markers if any(w in s.lower() for s in row["回包"])],
        }
    target_panel = [row["号"] for row in panel if row["service"] == TARGET]
    names = [x["号"] for x in rows if x["号"] in ids["F"] and contains(x)]
    remaining = sorted(set(ids["N"]) & set(names + target_panel))
    return {
        "comparison": match,
        "omitted": omitted,
        "usable": ids,
        "details": details,
        "named": names,
        "panel": target_panel,
        "remaining": remaining,
        "sizes": {a: len(t) for a, t in prompts.items()},
    }, prompts


def order():
    rng = Random(SEED)
    a = list(ARMS)
    out = []
    for i in range(8):
        if i % 4 == 0:
            rng.shuffle(a)
        out.extend([[CASE, name + str(i + 1)] for name in a])
        a = a[1:] + a[:1]
    return p.intake.layout.numbered(out)


def prepare(root):
    spec, texts = stimuli(root)
    tasks = base.build(order(), texts, spec["usable"])
    return {
        **spec,
        "previous": base.prior.DIGEST,
        "seed": SEED,
        "version": c.r.s.engine.VERSION,
        "jobs": {"all": tasks.jobs},
        "seals": {"all": tasks.seal()},
    }, tasks


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["previous"] == base.prior.DIGEST)
    need(
        plan["seed"] == SEED
        and plan["jobs"] == {"all": order()}
        and plan["version"] == c.r.s.engine.VERSION
    )
    need(
        plan["seals"]["all"]["model"] == h.EXECUTOR == "gpt-6.2-sol"
        and plan["seals"]["all"]["effort"] == "high"
    )
    need(
        plan["remaining"]
        == sorted(set(plan["usable"]["N"]) & set(plan["named"] + plan["panel"]))
    )
    return plan


def execute(root, stage="all", *, run=False):
    parent = root / FOLDER
    need(stage == "all" and (not run or not parent.exists()))
    plan, task = prepare(root)
    need(plan == verified() and plan["remaining"])
    block, _ = p.intake.run.read(task, parent / stage, run)
    base.refs_from(block, stage, plan, CASE)
    need(sum(x.stat().st_size for x in parent.rglob("*") if x.is_file()) < 64 * 1024**2)
    return block
