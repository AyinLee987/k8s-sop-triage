"""R405. Same observations in A, B and D. M repeats the initial metric screen."""

from itertools import permutations
from random import Random

from scripts import ticket_trace as traces

t, h, need = traces.t, traces.h, traces.need
DOC = t.DOC.with_name("TICKET_FOLLOW.json")
DIGEST = "0668fcc4be608e2dfff047b144556a17c275f81bec9f7dacd04a23b4d3781187"
ARMS = "ABDM"
FOLDER = "ticket405-follow"


def schedule(keys):
    keys = sorted(keys)
    need(keys and len(keys) == len(set(keys)))
    rng = Random(t.SEED)
    rng.shuffle(keys)
    orders = list(permutations(ARMS))
    jobs = []
    for i, k in enumerate(keys):
        if i % len(orders) == 0:
            rng.shuffle(orders)
        jobs.extend([k, a] for a in orders[i % len(orders)])
    return t.base.session.layout.numbered(jobs)


def build(data, first, observations):
    pages, names = data["pages"], data["services"]
    need(set(first) == {k for k, v in pages.items() if v["eligible"]})
    need(set(observations) == {k for k, v in first.items() if v})
    jobs = schedule([k for k, v in observations.items() if v["eligible"]])
    texts = {}
    for j, (k, a) in jobs.items():
        trace = observations[k]["trace"] if a != "M" else None
        texts[j] = t.prompt(names, pages[k], trace, first[k] if a == "A" else None)
    task = t.base.stage(names, jobs, texts)
    return {
        "sources": [t.prefix.DIGEST, traces.first.run.DIGEST, traces.DIGEST],
        "seed": t.SEED,
        "version": t.base.VERSION,
        "names": names,
        "jobs": jobs,
        "seal": task.seal(),
    }, task


def prepare():
    data = t.prefix.verified()
    answers, _ = traces.first.run.verified()
    d, task = build(data, answers, traces.verified())
    _, old = t.build(data)
    original = {k: old.prompts[j] for j, (k, _) in old.jobs.items()}
    need(
        all(
            task.prompts[j] == original[k]
            for j, (k, a) in task.jobs.items()
            if a == "M"
        )
    )
    return d, task


def collect():
    return prepare()[0]


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


def play(root, run=False):
    if run:
        need(traces.eligibility()["advance"])
    plan, task = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    return {"input": DIGEST, "part": t.base.launch(plan, task, root / FOLDER, run)}
