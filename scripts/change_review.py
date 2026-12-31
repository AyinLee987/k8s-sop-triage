"""R408. Re-run only differing service choices and isolate the joint judgment task."""

import json
from itertools import permutations
from random import Random

from scripts import ticket_audit as old

h, need = old.h, old.need
SEED = 202701408
ARMS = "JPS"
DOC = old.DOC.with_name("CHANGE_REVIEW.json")
DIGEST = "37ce57badd83a6c49f88006add5012c98b6abc999763e8909b2a74b44db288d5"
FOLDER = "change408"


def order(keys):
    keys = sorted(keys)
    need(keys and len(keys) == len(set(keys)))
    rng = Random(SEED)
    rng.shuffle(keys)
    options = list(permutations(ARMS))
    jobs = []
    for i, k in enumerate(keys):
        if i % len(options) == 0:
            rng.shuffle(options)
        jobs.extend([k, a] for a in options[i % len(options)])
    return old.session.layout.numbered(jobs)


def inputs(plan, tasks):
    prompts = {}
    for j, (k, a) in plan["jobs"].items():
        task = tasks[j]
        need(task.seal() == plan["seal"][j])
        need(task.jobs == {j: [k, a]} and a in ("J", "P"))
        pair = prompts.setdefault(k, {})
        need(a not in pair)
        pair[a] = task.prompts[j]

    selected = {}
    for k, arms in prompts.items():
        need(arms.keys() == {"J", "P"})
        body = json.loads(arms["J"].rsplit("\n", 1)[-1])
        first = body.pop("第一次登记")
        second = body.pop("第二次登记")
        need(body == json.loads(arms["P"].rsplit("\n", 1)[-1]))
        if first["service"] == second["service"]:
            continue
        # Retain how registrations were made, dropping only the request to judge steps.
        intro, marker, _ = old.ASK.partition("请同时判断")
        need(marker and arms["J"].count(old.ASK) == 1)
        view = arms["J"].replace(old.ASK, intro)
        need("wrong" not in view and "暂缓。" in intro)
        selected[k] = {**arms, "S": view}
    return selected


def build(plan, tasks):
    text = inputs(plan, tasks)
    jobs = order(text)
    staged = {}
    for j, (k, a) in jobs.items():
        if a == "S":
            shape = h.schema(service=plan["names"], evidence="string")
            staged[j] = old.session.layout.Stage(
                h.EXECUTOR,
                shape,
                {j: [k, a]},
                {j: text[k][a]},
                lambda _, v, fmt=shape: old.session.record(v, fmt),
            )
        else:
            staged[j] = old.task(j, jobs[j], plan["names"], text[k][a])
    return {
        "source": old.DIGEST,
        "seed": SEED,
        "version": plan["version"],
        "names": plan["names"],
        "jobs": jobs,
        "seal": {j: task.seal() for j, task in staged.items()},
    }, staged


def prepare():
    source, tasks = old.prepare()
    need(h.digest(source) == old.DIGEST and source == h.get(old.DOC))
    plan, staged = build(source, tasks)
    need(len(plan["jobs"]) == 51)
    return plan, staged


def collect():
    return prepare()[0]


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def play(root, run=False):
    plan, tasks = prepare()
    need(h.digest(plan) == DIGEST and h.get(DOC) == plan)
    return old.play_tasks(plan, tasks, root / FOLDER, run)
