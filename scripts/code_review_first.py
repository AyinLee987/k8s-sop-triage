"""R406. Show only the metric board, with the identical Sol registration prompt."""

import re
from random import Random

from scripts import code_review_pages as source
from scripts import ticket_first as t

h, need = t.h, t.need
DOC = source.DOC.with_name("CODE_REVIEW_FIRST.json")
DIGEST = "fe4778553d0cae093115a9d790c515eaaf1f9d3c1252f760adcedae66f51ceb8"
FOLDER = "code406-first"


def build(data):
    names, pages = data["services"], data["pages"]
    keys = sorted(k for k, v in pages.items() if v["eligible"])
    need(len(keys) >= 5)
    Random(source.SEED).shuffle(keys)
    jobs = t.base.session.layout.numbered([[k, "first"] for k in keys])
    prompts = {}
    for j, (k, _) in jobs.items():
        text = t.prompt(names, pages[k])
        need(not re.search(r"(?i)\bc\d{3}\b|re3tt_|\btrace\b|\bserviceName\b", text))
        prompts[j] = text
    task = t.base.stage(names, jobs, prompts)
    return {
        "source": source.DIGEST,
        "seed": source.SEED,
        "version": t.base.VERSION,
        "names": names,
        "jobs": jobs,
        "seal": task.seal(),
    }, task


def collect():
    return build(source.verified())[0]


def verified():
    plan = h.get(DOC)
    need(h.digest(plan) == DIGEST and plan == collect())
    return plan


def play(root, run=False):
    plan, task = build(source.verified())
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    return {"input": DIGEST, "part": t.base.launch(plan, task, root / FOLDER, run)}
