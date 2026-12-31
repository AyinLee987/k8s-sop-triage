"""R421. Blindly re-read ticket telemetry with or without outside-time counts."""

import itertools
import re
from random import Random

from scripts import query_joint as observed
from scripts import ticket_follow as old

t, h, need = old.t, old.h, old.need
DOC = observed.DOC.with_name("OUTER_REVIEW.json")
DIGEST = "7ef270a542f4de4edb1aa8a98abd1cf2fd0aef74ff381abf109d02324b5131c6"
ARMS = "ABC"
SEED = 202701421
FOLDER = "outer421"
NOTE = """补充核对追踪首行记录方的一个接口。find 记录的是调用时观察到的耗时，不能单独量出库内执行时间。选取前窗与该查询配对的本服务 HTTP 请求数最多的接口。对每笔完整配对请求，计算同动词跨服务直接父 HTTP 时长减去本服务 HTTP 时长。差值可能包含处理、排队、传输等开销，不能单凭它确定哪一侧故障。
前后窗各按追踪去重。上下界表示其中至少一笔差值达到 100 毫秒的追踪数。下界只计可核实记录，上界还包括外层计时无法核实的追踪。null 表示本次未展示该数值。"""


def panel(k, raw, measure, trace, show):
    route = raw["cases"][k]
    need(route["ready"] and route["operation"])
    info = {"记录方": trace[0][0], "接口": route["operation"]}
    for name, part in zip(("前窗", "后窗"), measure["cases"][k], strict=True):
        stats = part["traces"]
        info[name] = {
            "追踪总数": stats["n"],
            "上下界": stats["outer"] if show else None,
        }
    return info


def prompt(base, extra):
    text = base + "\n" + NOTE + "\n" + h.encode(extra)
    need(
        not re.search(
            r"(?i)\bt\d{3}\b|re[123]tt_|\.parquet|root_cause|inject_time|上次登记|通过门槛",
            text,
        )
    )
    h.safe(text)
    return text


def order(keys, seed):
    rng = Random(seed)
    keys = sorted(keys)
    rng.shuffle(keys)
    combos = list(itertools.permutations(ARMS))
    jobs = []
    for i, k in enumerate(keys):
        if i % len(combos) == 0:
            rng.shuffle(combos)
        jobs.extend([k, a] for a in combos[i % len(combos)])
    return t.base.session.layout.numbered(jobs)


def inputs():
    raw = observed.p.verified()
    measure = observed.verified()
    traces = old.traces.verified()
    previous, original = old.prepare()
    need(h.digest(previous) == old.DIGEST and previous == h.get(old.DOC))
    lookup = {
        k: original.prompts[j]
        for j, (k, a) in previous["jobs"].items()
        if a == "B" and k in measure["cases"]
    }
    need(len(lookup) == 13 and set(lookup) == set(measure["cases"]))
    panels = {}
    prompts = {}
    for k in sorted(lookup):
        trace = traces[k]["trace"]
        panels[k] = panel(k, raw, measure, trace, True)
        prompts[k, "A"] = lookup[k]
        for a in "BC":
            prompts[k, a] = prompt(lookup[k], panel(k, raw, measure, trace, a == "C"))
    return previous["names"], panels, prompts


def prepare():
    names, panels, prompts = inputs()
    stages, tasks = {}, {}
    for i, stage in enumerate(("one", "two")):
        jobs = order(panels, SEED + i)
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
    return {
        "sources": [old.DIGEST, observed.p.DIGEST, observed.DIGEST],
        "panels": panels,
        "stages": stages,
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
        from scripts import outer_review_result as result

        need(result.verified()["score"]["advance"])
    plan, tasks = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    part = t.base.launch(
        plan["stages"][stage], tasks[stage], root / (FOLDER + "-" + stage), run
    )
    return {"input": DIGEST, "stage": stage, "part": part}
