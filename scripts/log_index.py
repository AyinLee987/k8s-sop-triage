"""R358. Keep the input and schema fixed except for the registered receipt and reference policy."""

import json
from random import Random

from scripts import cited_page_result as prior

c, h, p, need = prior.c, prior.h, prior.p, prior.need
DOC = c.DOC.with_name("LOG_INDEX_PLAN.json")
DIGEST = "046b30149dc5d3d090ac08ff990418127726574edf73cd3467d2eff615224804"
FOLDER = "logindex358"
SEED = 202612358
CASE = "FL01"
STAGES = {"base": "FD", "index": "IM"}
OPTION = "若判断需要综合多页且没有单页足以作为引用，ref 也可以填 0。"
MARK = "〔只保留查询索引，正文未附。此条仅表明做过该查询。〕"


def schedule(seed, stages, case):
    rng = Random(seed)
    result = {}
    for stage, codes in stages.items():
        order = list(codes)
        rng.shuffle(order)
        need(len(order) == 4)
        result[stage] = p.intake.layout.numbered(
            [[case, t + str(i + 1)] for i in range(4) for t in order[i:] + order[:i]]
        )
    return result


def base_inputs(root):
    prior.verified()
    original, tasks = c.prepare(root)
    need(original == c.verified())
    case = original["cases"][CASE]
    need(case["cited"]["n"] == 13 and case["control"]["n"] == 8)
    old = {}
    for task in tasks.values():
        for j, (k, code) in task.jobs.items():
            if k != CASE:
                continue
            if code[0] in ("L", "C"):
                need(old.setdefault(code[0], task.prompts[j]) == task.prompts[j])
    return old["L"], old["C"], case["usable"]


def masked(rows, n):
    need(
        p.inp.choices(rows).count(n) == 1
        and rows[n - 1]["号"] == n
        and rows[n - 1]["工具"] == "logs"
    )
    return [{**row, "回包": [MARK]} if row["号"] == n else row for row in rows]


def variants(root):
    full, dropped, refs = base_inputs(root)
    before, encoded = full.rsplit("\n", 1)
    need(before == c.r.s.ASK + "\n" + p.NOTE)
    packet = json.loads(encoded)
    pages = packet["查询"]
    need(
        dropped
        == before
        + "\n"
        + h.encode({**packet, "查询": [x for x in pages if x["号"] != 13]})
    )
    texts, usable = {}, {}
    for arm, rows in (
        ("F", pages),
        ("D", [x for x in pages if x["号"] != 13]),
        ("I", masked(pages, 13)),
        ("M", masked(pages, 8)),
    ):
        body = h.encode({**packet, "查询": rows})
        for ref in "RZ":
            code = arm + ref
            ask = c.r.s.ASK + (OPTION if ref == "Z" else "")
            text = f"{ask}\n{p.NOTE}\n{body}"
            h.safe(text)
            need(not p.inp.LEAK.search(text))
            texts[code] = text
            usable[code] = refs["C" if arm == "D" else "L"] + (
                [0] if ref == "Z" else []
            )
    need(texts["FR"] == full and texts["DR"] == dropped)
    return texts, usable


def build(group, texts, usable):
    def check(j, result):
        _, code = group[j]
        return p.intake.mark(result, usable[code[:-1]])

    return p.intake.layout.Stage(
        h.EXECUTOR,
        p.intake.SHAPE,
        group,
        {j: texts[code[:-1]] for j, (_, code) in group.items()},
        check,
    )


def orders():
    return schedule(
        SEED,
        {name: [a + x for a in aa for x in "RZ"] for name, aa in STAGES.items()},
        CASE,
    )


def prepare(root):
    texts, usable = variants(root)
    order = orders()
    tasks = {k: build(group, texts, usable) for k, group in order.items()}
    return {
        "previous": prior.DIGEST,
        "seed": SEED,
        "version": c.r.s.engine.VERSION,
        "jobs": order,
        "usable": usable,
        "seals": {a: v.seal() for a, v in tasks.items()},
        "sizes": {a: len(text) for a, text in texts.items()},
    }, tasks


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["previous"] == prior.DIGEST)
    need(
        plan["version"] == c.r.s.engine.VERSION
        and plan["jobs"] == orders()
        and plan["seed"] == SEED
    )
    for seal in plan["seals"].values():
        need(seal["model"] == h.EXECUTOR == "gpt-6.2-sol" and seal["effort"] == "high")
    return plan


def refs_from(block, stage, plan, case):
    all_ids = sorted(set().union(*map(set, plan["usable"].values())))
    p.intake.values(
        block,
        plan["jobs"][stage],
        plan["seals"][stage],
        {case: {"data": {"usable": all_ids}}},
        "data",
    )
    votes = {}
    for (k, code), v in p.intake.feedback.marks(block["part"]):
        need(k == case and code not in votes)
        if v is not None:
            need(set(v["refs"].values()) <= set(plan["usable"][code[:-1]]))
        votes[code] = v["refs"] if v is not None else None
    return votes


def execute(root, stage, *, run=False):
    base = root / FOLDER
    need(not run or not (base / stage).exists())
    plan, tasks = prepare(root)
    need(plan == verified())
    if stage == "index":
        from scripts import log_index_score as score

        first, _ = p.intake.run.read(tasks["base"], base / "base", False)
        need(score.evaluate(refs_from(first, "base", plan, CASE))["proceed"])
    block, _ = p.intake.run.read(tasks[stage], base / stage, run)
    refs_from(block, stage, plan, CASE)
    need(sum(x.stat().st_size for x in base.rglob("*") if x.is_file()) < 64 * 1024**2)
    return block
