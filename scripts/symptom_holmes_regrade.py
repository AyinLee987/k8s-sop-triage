"""R239. Two blinded Astra readings for new HolmesGPT edits. Deduplicate identical copies."""

from __future__ import annotations

import argparse
from pathlib import Path

from scripts import symptom_holmes_score as symptom

h, need, cross, prior = symptom.h, symptom.need, symptom.cross, symptom.prior
g = symptom.hm.number.g
ARCHIVE = "ff9996fb1a8e124bda8ba254bf7372e36900416f269b05a0d965b39ae7e58cd2"
SEED = 2026123239
SIGN = "9a0dfe927f713f52af29e43c590d289e9f800027aee704e0676c9a0f2cb8e019"
DOC = prior.ROOT / "SYMPTOM_HOLMES_REGRADE.json"
DIGEST = "1eee3eb1e91b52e966c1f7b27b62e0cab73eb72d3491fcfe415cd546fd57d976"


def plans():
    symptom.check()
    rows, _ = symptom.decisions(h.get(symptom.DOC))
    return {s: {a: m or [] for a, m in row.items()} for s, row in rows.items()}


def original():
    data = h.get(prior.ROOT / "HOLMES_REVISIONS.json")
    need(h.digest(data) == ARCHIVE)
    prior.cost(data)
    jobs = cross.plan(cross.routes())
    need(len(jobs) == 102 and jobs.keys() == data.keys())
    marks = {
        (s, tuple(m), rep): prior.judge(s[:4], data[k]["marks"])
        for k, (s, m, rep) in jobs.items()
    }
    need(len(marks) == 102 and all(marks.values()))
    return data, jobs, marks


def verify(root, papers):
    data, jobs, marks = original()
    cases = {s: s[:4] for s in papers}
    prompts = {
        k: g.t.grade.prompt(cases[s], cross.paper_text(papers[s], m))
        for k, (s, m, _) in jobs.items()
    }
    g.verify_ledger(
        root / "grades203", cases, jobs, prompts, symptom.historical.LOCK, data
    )
    return marks


def design(actions, marks):
    jobs = g.design(actions, marks, seed=SEED)
    need(len(jobs) <= 42)
    return jobs


def stage(root):
    need(symptom.recover(root / "symptom238a") == h.get(symptom.DOC))
    papers = symptom.hm.sources()
    marks = verify(root, papers)
    jobs = design(plans(), marks)
    prompts = {
        k: g.t.grade.prompt(s[:4], cross.paper_text(papers[s], m))
        for k, (s, m, _) in jobs.items()
    }

    def parse(k, x):
        return g.t.grade.inspect(jobs[k][0][:4], x)

    return g.t.Stage(h.EDITOR, g.t.grade.SHAPE, jobs, prompts, parse)


def execute(root, *, run=False):
    batch = stage(root)
    need(h.EDITOR == "gpt-6.3-astra" and batch.seal()["sign"] == SIGN)
    d = root / "symptom239a"
    if run:
        d.mkdir()
    ledger = g.sessions.execute(batch, d, run)
    need({p.name for p in d.iterdir() if p.is_dir()} == batch.jobs.keys())
    need(sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) < 128 * 1024**2)
    return g.sessions.project(ledger)


def paired(actions, marks, group, rep):
    def read(arm):
        return {s: marks[s, tuple(actions[s][arm]), rep] for s in sorted(group)}

    def delta(arm, ref):
        return {
            metric: prior.compare(read(ref), read(arm), metric)
            for metric in ("success", "strict")
        }

    return {
        "vs_original": {a: delta(a, "O") for a in symptom.ARMS},
        "contrasts": {
            "Q" + str(i) + "-" + ref: delta("Q" + str(i), ref)
            for i in (1, 2)
            for ref in ("B" + str(i), "R", "C" + str(i))
        },
    }


def summarize(new):
    actions = plans()
    _, _, marks = original()
    jobs = design(actions, marks)
    need(new.keys() == jobs.keys())
    cost = prior.cost(new)
    for k, (s, m, rep) in jobs.items():
        key = s, tuple(m), rep
        need(key not in marks)
        marks[key] = prior.judge(s[:4], new[k]["marks"])
    versions = prior.variants.variants(actions)
    return {
        "cost": cost,
        "versions": sum(map(len, versions.values())),
        "per_read": {
            p: [paired(actions, marks, group, rep) for rep in (1, 2)]
            for p, group in symptom.groups().items()
        },
    }


def check():
    new = h.get(DOC)
    need(h.digest(new) == DIGEST)
    return summarize(new)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(execute(args.root.resolve()) == h.get(DOC))
    print(h.encode(check()))
