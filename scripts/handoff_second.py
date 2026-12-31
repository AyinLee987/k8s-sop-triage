"""R403. Compare visibility of the initial assignment to two unseen re-reads."""

from itertools import permutations
from random import Random

from scripts import handoff_first_run as first

t, h, need = first.t, first.h, first.need
DOC = t.DOC.with_name("HANDOFF_SECOND.json")
DIGEST = None
ARMS = "ABD"
FOLDER = "handoff403-second"


def schedule(eligible):
    keys = sorted(eligible)
    need(len(keys) > 0 and len(keys) == len(set(keys)))
    rng = Random(t.SEED)
    rng.shuffle(keys)
    variants = list(permutations(ARMS))
    jobs = []
    for i, k in enumerate(keys):
        if i % len(variants) == 0:
            rng.shuffle(variants)
        jobs.extend([k, arm] for arm in variants[i % len(variants)])
    return t.session.layout.numbered(jobs)


def build(data, choices):
    pages, names = data["pages"], data["services"]
    need(pages.keys() == choices.keys())
    jobs = schedule([k for k, v in choices.items() if v is not None])
    texts = {}
    for j, (k, arm) in jobs.items():
        windows = {w: pages[k][w] for w in ("60", "180")}
        texts[j] = t.prompt(names, windows, choices[k] if arm == "A" else None)
    task = t.stage(names, jobs, texts)
    return {
        "sources": [t.windows.DIGEST, first.DIGEST],
        "version": t.VERSION,
        "seed": t.SEED,
        "names": names,
        "jobs": jobs,
        "seal": task.seal(),
    }, task


def prepare():
    choices, _ = first.verified()
    return build(t.windows.verified(), choices)


def collect():
    return prepare()[0]


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def play(root, run=False):
    if run:
        from scripts import handoff_first_result

        need(handoff_first_result.verified()["score"]["advance"])
    plan, task = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    return {"input": DIGEST, "part": t.launch(plan, task, root / FOLDER, run)}
