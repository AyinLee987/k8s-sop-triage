"""R282. Paired scope decisions and anonymous V4 readings on original and edited reports."""

from __future__ import annotations

from random import Random

from scripts import history_edits as edit
from scripts import impact_register as reg
from scripts import impact_split as split
from scripts import nic_workorder_score as old

h, need, grade = reg.h, reg.need, old.r
w = grade.w
SIGN = "3e6ff26a3c785738c82a7451d9a2f3f2ea6ed6ba1178c99446b3bbb82e65451c"
SEED = 2026123282
ARMS = ("plain", "no")
VERSIONS = ("original", "annex")


def design(kind):
    need(kind in ("review", "grade"))
    stage = kind == "grade"
    rng = Random(SEED + int(stage))
    keys = sorted(split.labels())
    jobs = []
    for r in (1, 2):
        if stage:
            batch = [[k, v, r] for k in keys for v in VERSIONS]
            rng.shuffle(batch)
            jobs.extend(batch)
        else:
            for k in rng.sample(keys, len(keys)):
                jobs.extend([k, arm, r] for arm in rng.sample(ARMS, len(ARMS)))
    return w.q.t.numbered(jobs)


def contrasted(answer):
    obj, status = w.diagnosis_block(answer)
    need(status == "complete")
    items = obj["root_causes"]
    need([x["role"] for x in items] == ["primary", "secondary"])
    paper = {"answer": answer, "list": items}
    other = edit.materialize(paper, [2])
    after, state = w.diagnosis_block(other)
    retained = {k: v for k, v in items[1].items() if k != "role"}
    need(
        state == "complete"
        and after == {**obj, "root_causes": [items[0]]}
        and other.count(edit.NOTE) == 1
        and edit.NOTE not in answer
        and h.encode(retained) in other.split(edit.NOTE, 1)[1]
    )
    return {"original": answer, "annex": other}


def reviews(packets):
    jobs = design("review")
    need(packets.keys() == split.labels().keys())
    need(all(reg.reference(x["工单"]) == "no" for x in packets.values()))
    prompts = {j: reg.prompt(packets[k], arm) for j, (k, arm, _) in jobs.items()}

    def decode(j, x):
        return reg.last.q.prior.decode(packets[jobs[j][0]], "extract", x)

    return w.q.t.Stage(h.EXECUTOR, reg.last.q.prior.SHAPE, jobs, prompts, decode)


def grades(answers):
    jobs = design("grade")
    cases = {k: v[:4] for k, v in split.labels().items()}
    versions = {k: contrasted(answers[k]) for k in cases}
    prompts = {
        j: grade.prompt(cases[k], versions[k][v]) for j, (k, v, _) in jobs.items()
    }

    def decode(j, x):
        k, v, _ = jobs[j]
        return grade.inspect(cases[k], versions[k][v], x)

    return w.q.t.Stage(h.EDITOR, grade.SHAPE, jobs, prompts, decode)


def setup(root):
    packets = split.materials(root)
    authors, answers = w.answers(root)
    original = old.check()["trial"]
    need(authors == original["authors"] and len(answers) == 48)
    need(h.digest(grade.prepare(answers).seal()) == grade.SIGN)
    need(set(packets) == {k for k, v in authors.items() if v["marks"]["secondary"]})
    stages = {"review": reviews(packets), "grade": grades(answers)}
    for x in stages.values():
        need(len(x.jobs) == 128 and len(set(x.prompts.values())) == 64)
        for p in x.prompts.values():
            h.safe(p)
    return stages


def execute(root, *, run=False):
    stages = setup(root)
    need(h.digest([x.seal() for x in stages.values()]) == SIGN)
    need(
        stages["review"].model == "gpt-6.2-sol"
        and stages["grade"].model == "gpt-6.3-astra"
    )
    folder = root / "whole282a"
    if run:
        folder.mkdir()
    rows = {}
    for kind, stage in stages.items():
        data = w.q.sessions.execute(stage, folder / kind, run)
        need(
            {p.name for p in (folder / kind).iterdir() if p.is_dir()}
            == stage.jobs.keys()
        )
        rows[kind] = w.q.sessions.project(data)
        need(
            sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
            < 192 * 1024**2
        )
    return rows
