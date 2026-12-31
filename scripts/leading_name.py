"""R409. Hold the operation-name intervention constant across two row positions."""

from random import Random

from scripts import operation_name as old

t, h, need = old.t, old.h, old.need
DOC = old.DOC.with_name("LEADING_NAME.json")
DIGEST = "ce304a085312cdf42da5cee05c97d3ecd9b63b08d85b8a0c96d5e2bbaaf3c283"
SEED = 202701409
ARMS = "OFUV"
FOLDER = "leading409"
TRACE = t.TRACE.replace("报错率差排序", "报错率差计算变化分").replace(
    "靠前可能只是受波及", "按分数选入，展示顺序不代表排名，分数高也可能只是受波及"
)


def schedule(keys, seed):
    keys = sorted(keys)
    need(keys and len(set(keys)) == len(keys))
    rng = Random(seed)
    rng.shuffle(keys)
    jobs = []
    arms = list(ARMS)
    offsets = list(range(4))
    for i, k in enumerate(keys):
        if i % 4 == 0:
            rng.shuffle(arms)
            rng.shuffle(offsets)
        start = offsets[i % 4]
        jobs.extend([k, a] for a in arms[start:] + arms[:start])
    return t.base.session.layout.numbered(jobs)


def screens(rows):
    name = rows[0][1]
    need(name.startswith("find ts.") and len(rows) >= 11)
    _, groups = old.grouping(rows)
    need("C" in groups)
    masked, _ = old.mask(rows, groups["X"])
    indexes = [i for i, row in enumerate(rows) if row[1] == name]
    selected = [masked[i] if i in indexes else row for i, row in enumerate(rows)]
    need(len({selected[i][1] for i in indexes}) == 1)
    result = {}
    for a in ARMS:
        page = list(rows if a in "OU" else selected)
        if a in "UV":
            page[0], page[10] = page[10], page[0]
        result[a] = page
    return result, {
        "ranks": [i + 1 for i in indexes],
        "services": sorted({rows[i][0] for i in indexes}),
        "alias": selected[0][1],
    }


def build(source, data, traces):
    names = data["services"]
    groups = {}
    prompts = {}
    for k, meta in sorted(source["groups"].items()):
        rows = traces[k]["trace"]
        if "C" not in meta["ranks"] or not rows[0][1].startswith("find ts."):
            continue
        need(traces[k]["eligible"])
        pages, groups[k] = screens(rows)
        for a, board in pages.items():
            text = t.prompt(names, data["pages"][k], board)
            need(text.count(t.TRACE) == 1 and TRACE != t.TRACE)
            prompts[k, a] = text.replace(t.TRACE, TRACE)
    stages = {}
    tasks = {}
    for i, stage in enumerate(("one", "two")):
        jobs = schedule(groups, SEED + i)
        texts = {j: prompts[k, a] for j, (k, a) in jobs.items()}
        task = t.base.stage(names, jobs, texts)
        tasks[stage] = task
        stages[stage] = {
            "seed": SEED + i,
            "version": t.base.VERSION,
            "names": names,
            "jobs": jobs,
            "seal": task.seal(),
        }
    return {"source": old.DIGEST, "groups": groups, "stages": stages}, tasks


def prepare():
    plan, tasks = build(old.verified(), t.prefix.verified(), old.old.traces.verified())
    need(len(plan["groups"]) == 14)
    return plan, tasks


def collect():
    return prepare()[0]


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan == collect())
    return plan


def play(root, run=False, stage="one"):
    need(stage in ("one", "two"))
    if run and stage == "two":
        from scripts import leading_name_result as report

        need(report.verified()["score"]["advance"])
    plan, tasks = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    part = t.base.launch(
        plan["stages"][stage], tasks[stage], root / (FOLDER + "-" + stage), run
    )
    return {"input": DIGEST, "stage": stage, "part": part}
