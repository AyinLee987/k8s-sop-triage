"""R363. Ask for a second check, then require a decision per service if necessary."""

from random import Random

from scripts import pod_window_sessions as prior
from scripts import rpc_result

p, h, need = prior.p, prior.h, prior.need
engine = p.intake.run.engine
DOC = prior.DOC.with_name("SECOND_SERVICE_PLAN.json")
DIGEST = "2acd7333fb52806e34d356602ffd7a5de9a92272809a48e4a80b04983f370d3f"
FOLDER = "second363"
SEED = 202612363
DOUBLES = ("FL04", "FL08")
STAGES = {"hint": "WQ", "grid": "QR", "confirm_hint": "WQ", "confirm_grid": "QR"}
HINT = "即使已有一个解释，也请逐个核对其余候选，再按同样标准登记。"
LIST = "suspects 中每项用 service 填候选原名，不重复。ref 填最支持该项的单个成功查询或附表行的整数编号（号）。没有足够迹象可填空数组。"
GRID = "每个候选服务名对应一个整数字段。登记该服务时填最支持该项的单个成功查询或附表行的整数编号（号），未登记的服务一律填 0。没有足够迹象可全部填 0。"
SHAPE = h.schema(**dict.fromkeys(p.inp.NAMES, "integer"))


def cases(stage):
    need(stage in STAGES)
    keys = sorted(p.verified())
    return [k for k in keys if (k in DOUBLES) == (not stage.startswith("confirm"))]


def order(stage):
    keys = cases(stage)
    rng = Random(SEED + list(STAGES).index(stage))
    rng.shuffle(keys)
    arms = STAGES[stage]
    first = {k: arms[:: (-1 if i % 2 else 1)] for i, k in enumerate(keys)}
    jobs = []
    for rep in "12":
        rng.shuffle(keys)
        for k in keys:
            group = first[k]
            jobs.extend([k, a + rep] for a in (group if rep == "1" else group[::-1]))
    return p.intake.layout.numbered(jobs)


def prompts(w):
    ask = prior.r.s.ASK
    need(w.startswith(ask + "\n") and ask.count(LIST) == 1 and HINT not in w)
    q = w.replace(LIST, HINT + "\n" + LIST, 1)
    data = {"W": w, "Q": q, "R": q.replace(LIST, GRID, 1)}
    for v in data.values():
        h.safe(v)
        need(not p.inp.LEAK.search(v))
        need(v.rsplit("\n", 1)[1] == w.rsplit("\n", 1)[1])
    return data


def mark_grid(data, usable):
    need(type(data) is dict and set(data) == set(p.inp.NAMES))
    need(all(type(n) is int and (n == 0 or n in usable) for n in data.values()))
    return {
        "refs": {s: data[s] for s in p.inp.NAMES if data[s] != 0},
        "sha": h.digest(data),
    }


class Round(engine.Pair):
    def decode(self, j, data):
        k, code = self.jobs[j]
        ids = self.usable[k]
        return (mark_grid if code[0] == "R" else p.intake.mark)(data, ids)


def prepare(root):
    info, old = prior.prepare(root)
    need(info == prior.verified())
    texts = {
        k: prompts(old.prompts[j]) for j, (k, a) in info["jobs"].items() if a == "W1"
    }
    for j, (k, a) in info["jobs"].items():
        if a.startswith("W"):
            text = h.get(root / prior.FOLDER / "all" / j / "input.json")["prompt"]
            need(text == texts[k]["W"])
    usable = {k: info["usable"][k]["W"] for k in texts}
    tasks = {}
    for stage, arms in STAGES.items():
        jobs = order(stage)
        shape = {
            a + i: SHAPE if a == "R" else p.intake.SHAPE for a in arms for i in "12"
        }
        t = Round(jobs, {j: texts[k][code[0]] for j, (k, code) in jobs.items()}, shape)
        t.usable = usable
        tasks[stage] = t
    return {
        "prior": prior.DIGEST,
        "seed": SEED,
        "version": engine.VERSION,
        "jobs": {k: t.jobs for k, t in tasks.items()},
        "seals": {k: t.seal() for k, t in tasks.items()},
        "usable": usable,
        "sizes": {k: {a: len(t) for a, t in v.items()} for k, v in texts.items()},
    }, tasks


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan["prior"] == prior.DIGEST)
    need(plan["seed"] == SEED and plan["version"] == engine.VERSION)
    for stage in STAGES:
        need(plan["jobs"][stage] == order(stage))
        seal = plan["seals"][stage]
        need(seal["model"] == h.EXECUTOR == "gpt-6.2-sol" and seal["effort"] == "high")
        for code, d in seal["shapes"].items():
            need(d == h.digest(SHAPE if code.startswith("R") else p.intake.SHAPE))
    return plan


def assess(block, stage, plan):
    from scripts import second_service_score as score

    pages = {k: {"read": {"usable": plan["usable"][k]}} for k in cases(stage)}
    choices = p.intake.values(
        block, plan["jobs"][stage], plan["seals"][stage], pages, "read"
    )
    truth = prior.r.s.labels(pages)
    refs = {k: {} for k in pages}
    for (k, code), v in p.intake.feedback.marks(block["part"]):
        refs[k][code] = None if v is None else v["refs"]
    return {
        "cost": rpc_result.cost(block),
        "refs": refs,
        "score": score.evaluate(stage, choices, truth),
    }


def execute(root, stage, *, run=False):
    folder = root / FOLDER
    need(stage in STAGES and (not run or not (folder / stage).exists()))
    plan, tasks = prepare(root)
    need(plan == verified())
    current = "hint"
    while current != stage:
        need(current is not None)
        block, _ = p.intake.run.read(tasks[current], folder / current, False)
        current = assess(block, current, plan)["score"]["next"]
    block, _ = p.intake.run.read(tasks[stage], folder / stage, run)
    assess(block, stage, plan)
    need(sum(x.stat().st_size for x in folder.rglob("*") if x.is_file()) < 64 * 1024**2)
    return block
