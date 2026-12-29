"""R255. Separate missing author evidence from a presumption against the original item."""

from __future__ import annotations

import re
from random import Random

from scripts import handoff_scope as prior

h, need = prior.h, prior.need
SEED = 2026123255
ARMS = ("F", "E", "G", "EG")
PAIRS = (("F", "E"), ("G", "EG"), ("F", "G"), ("E", "EG"))
GUARD = (
    "请区分有证据推翻原归类与目前信息不足以重新证明原归类。仅凭后者不能将该项转到附记。"
)
SIGN = "e08757011ca48ec17c30465fbfba633dfab4860856daa85248591de933d29d6b"


def slots():
    return {k: v for k, v in prior.slots().items() if not k.startswith("D")}


def include(base, items):
    rows = []
    for row, item in zip(base["初稿"], items, strict=True):
        need(all(row[k] == item[k] for k in prior.gate.DRAFT))
        details = item.get("evidence")
        need(
            type(details) is list
            and details
            and all(type(v) is str and v.strip() for v in details)
        )
        rows.append({**row, "evidence": details.copy()})
    packet = {**base, "初稿": rows}
    encoded = h.encode(packet)
    h.safe(encoded)
    need(
        not prior.draft.CASE_ID.search(encoded)
        and not prior.review.t.old.BLIND.search(encoded)
    )
    need(
        not re.search(
            r"HolmesGPT|deepseek|gpt-6\.|[a-z]:\\Users\\|results[/\\]holmes_batch",
            encoded,
            re.IGNORECASE,
        )
    )
    return packet


def archive(root):
    originals = prior.review.sources(root.parent / "v4-all-1221", root / "isolated233")
    originals.update(prior.hm.sources())
    old = prior.archive(root)
    need(prior.setup(old)[-1] == prior.SIGN)
    papers = {}
    for s in slots():
        p = originals[s]
        need(old[s] == prior.project(p["ticket"], p["list"]))
        papers[s] = include(old[s], p["list"])
    need(sum(len(r["evidence"]) for p in papers.values() for r in p["初稿"]) == 352)
    return papers


def prompt(paper, arm):
    need(arm in ARMS)
    base = prior.project(paper["工单"], paper["初稿"])
    text = prior.prompt(paper if "E" in arm else base, "F")
    if "G" in arm:
        need(text.count(prior.FORMAT) == 1)
        text = text.replace(prior.FORMAT, GUARD + "\n" + prior.FORMAT)
    return text


def design():
    rng = Random(SEED)
    names = sorted(slots())
    jobs = []
    for rep in (1, 2):
        for s in rng.sample(names, len(names)):
            jobs.extend([s, a, rep] for a in rng.sample(ARMS, len(ARMS)))
    return prior.review.t.numbered(jobs)


def setup(papers):
    jobs = design()
    need(len(jobs) == 264 and len(papers) == 33 and papers.keys() == slots().keys())
    prompts = {k: prompt(papers[s], a) for k, (s, a, _) in jobs.items()}
    shapes = dict.fromkeys(ARMS, prior.SHAPE)
    need(len(set(prompts.values())) == 132)
    lock = h.digest([jobs, prompts, shapes, h.EXECUTOR, "high"])
    return jobs, prompts, shapes, lock


def execute(root, *, run=False):
    folder = root / "evidence255a"
    packets = archive(root)
    batch = setup(packets)
    if run:
        need(not folder.exists())
        previous = root / "scope253a"
        need((previous / "summary.json").is_file())
        for k, (s, arm, _) in prior.design().items():
            if s in packets and arm == "F":
                need(
                    h.get(previous / k / "input.json")
                    == {
                        "prompt": prompt(packets[s], "F"),
                        "model": h.EXECUTOR,
                        "effort": "high",
                    }
                )

    def inspect(paper, arm, x):
        need(arm in ARMS)
        return prior.inspect(paper, "F", x)

    results = prior.review.batch_reviews(
        packets, batch, folder, SIGN, inspect, 256, run=run
    )
    for k, (s, _, _) in batch[0].items():
        prior.partition(packets[s], results[k]["marks"])
    return results
