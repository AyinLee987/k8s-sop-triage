"""R238. Frozen R235 prompts, applied to the HolmesGPT V4 formal and pilot reports."""

from __future__ import annotations

import re

from scripts import history_cross as cross
from scripts import symptom_numbering as number

h, need, r = number.h, number.need, number.r
old = cross.task
SEED = 2026123238
SIGN = "ea11d571b99641da5fdc58a59b0009e7f8444d89422840fd7cfc32c1b4090051"
SOURCE = "6abae26e0c453f4a784092803e0d8e4b1bcd369a711cf6f1432c64201b74520b"


def eligible():
    ref = cross.old.reference()
    return {s: sorted(i for k, i in ref if k == s) for s in old.roster()}


def design():
    jobs = r.plan(eligible(), seed=SEED)
    need(len(jobs) == 90)
    return jobs


def sources():
    papers = old.archive()
    need(h.digest(papers) == SOURCE)
    jobs = old.design()
    inputs = {k: old.prompt(papers[s], a) for k, (s, a, _) in jobs.items()}
    need(h.digest([jobs, inputs]) == r.t.edit.audit.LOCKS[196])
    root = old.archive_check.ROOT
    slots = eligible()
    for batch, cases in cross.old.BATCHES.items():
        for s in slots:
            if not s.startswith(cases):
                continue
            raw = old.io.read_response(root / batch / (s + ".json"))["result"]
            h.safe(raw)
            if s in old.EXCLUDED:
                need(not slots[s] and s not in papers)
                papers[s] = {"answer": raw}
                continue
            p = papers[s]
            p["answer"] = raw
            need(slots[s] == r.t.edit.secondaries(p))
            if slots[s]:
                need(p["ticket"].count("用户反馈：") == 1)
                number.review.revised(p, slots[s])
    need(papers.keys() == slots.keys())
    return papers


def setup(papers):
    batch = r.packets(papers, design())
    for msg in batch[1].values():
        need(
            not re.search(
                r"\bF[TLV]\d{2}\b|HolmesGPT|deepseek|results[/\\]holmes_batch|[A-Z]:\\Users\\",
                msg,
                re.IGNORECASE,
            )
        )
        need(not old.task.first.screen.old.BLIND.search(msg))
    return batch


def evaluate(paper, arm, answer):
    shifted = False
    try:
        marks = r.evaluate(paper, arm, answer)
    except ValueError:
        if arm != "C":
            raise
        marks = number.repair(paper, answer, "Q")
        shifted = True
    number.review.revised(paper, marks["move"])
    return {**marks, "shifted": shifted}


def execute(folder, *, run=False):
    papers = sources()
    return r.batch_reviews(papers, setup(papers), folder, SIGN, evaluate, 128, run=run)
