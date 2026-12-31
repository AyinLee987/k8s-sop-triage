"""R422. Remove certainty from the count intervals without changing the base ticket."""

from copy import deepcopy
from random import Random

from scripts import outer_review as source

t, h, need = source.t, source.h, source.need
DOC = source.DOC.with_name("WITHDRAW_WAIT.json")
DIGEST = "a3e5dc4719afc8ef0e263afd247877a12c26a6b710fbff4e546868b8f85ff4c8"
FOLDER = "withdraw422"
SEED = 202701422
ARMS = ("F1", "W1", "F2", "W2")


def widen(n, pair):
    lo, hi = pair
    need(all(type(v) is int for v in (lo, hi, n)) and 0 <= lo <= hi <= n)
    return [lo // 5, n - (n - hi) // 5]


def less(panel):
    out = deepcopy(panel)
    for win in ("前窗", "后窗"):
        row = panel[win]
        out[win]["上下界"] = widen(row["追踪总数"], row["上下界"])
    return out


def order(keys):
    rng = Random(SEED)
    jobs = []
    for rep in ("1", "2"):
        ids = sorted(keys)
        rng.shuffle(ids)
        starts = [i % 2 for i in range(len(ids))]
        rng.shuffle(starts)
        for k, start in zip(ids, starts, strict=True):
            jobs.extend([k, a + rep] for a in ("FW" if start == 0 else "WF"))
    return t.base.session.layout.numbered(jobs)


def prepare():
    past, tasks = source.prepare()
    need(h.digest(past) == source.DIGEST and h.get(source.DOC) == past)
    task = tasks["one"]
    texts = {(k, a): task.prompts[j] for j, (k, a) in task.jobs.items()}
    names = past["stages"]["one"]["names"]
    wanted = {}
    for k, p in past["panels"].items():
        base = texts[k, "A"]
        need(source.prompt(base, p) == texts[k, "C"])
        wanted[k, "F"] = texts[k, "C"]
        wanted[k, "W"] = source.prompt(base, less(p))
        need(wanted[k, "W"] != wanted[k, "F"])
    jobs = order(past["panels"])
    prompts = {j: wanted[k, arm[0]] for j, (k, arm) in jobs.items()}
    stage = t.base.stage(names, jobs, prompts)
    need(stage.schema == task.schema)
    return {
        "source": source.DIGEST,
        "seed": SEED,
        "version": t.base.VERSION,
        "names": names,
        "jobs": jobs,
        "seal": stage.seal(),
    }, stage


def collect():
    return prepare()[0]


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan == collect())
    return plan


def play(root, run=False):
    plan, task = prepare()
    need(plan == h.get(DOC) and h.digest(plan) == DIGEST)
    return {"input": DIGEST, "part": t.base.launch(plan, task, root / FOLDER, run)}
