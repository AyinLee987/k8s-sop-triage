"""R275. Vary only responsibility for an observed failure or the symptom review instruction."""

from __future__ import annotations

from collections import Counter
from random import Random

from scripts import handoff_scope as base
from scripts import nic_workorder as w
from triage import trajectory

h, need = w.h, w.need
SEED = 2026123275
SIGN = "bc557a406f000d3f6b6199c85a28c132e2c6a6c3688b797d0fcc856607feb00e"
ARMS = ("scope", "outcome")
MODES = ("original", "slow", "both")
REQUEST = "接班任务补充。页面慢和结账慢均在本次归因范围内。结账失败{term}本次归因范围内，也要保留相关调查记录。"
RULE = "先分清本单要求追查的结果与监控另外记录的影响，仅解释后者的条目另记，能解释前者一部分的仍保留在根因表。"


def prompt(data, arm, mode):
    need(arm in ARMS and mode in MODES)
    ticket = data["工单"]
    if mode != "original":
        extra = REQUEST.format(term="不在" if mode == "slow" else "也在")
        ticket += "\n\n" + extra
    msg = base.prompt({**data, "工单": ticket}, "S")
    need(msg.count(base.FORMAT) == 1)
    if arm == "outcome":
        msg = msg.replace(base.FORMAT, RULE + "\n" + base.FORMAT)
    h.safe(msg)
    return msg


def modes(case):
    need(case.startswith(("FL04-", "FL09-")))
    return MODES if case.startswith("FL09-") else ("original",)


def labels():
    return {
        j: k
        for j, (k, _, _) in w.design().items()
        if k.startswith("FL04") or k == "FL09-r2"
    }


def design():
    rng = Random(SEED)
    keys = [(j, mode) for j, k in labels().items() for mode in modes(k)]
    jobs = []
    for rep in (1, 2):
        batch = [[j, mode, a, rep] for j, mode in keys for a in ARMS]
        rng.shuffle(batch)
        jobs.extend(batch)
    return w.q.t.numbered(jobs)


def materials(root):
    _, answers = w.answers(root)
    tickets = {}
    for k, x, _ in w.prior.m.redecision.histories():
        if k in w.q.CASES:
            raw = w.prior.m.redecision.redecision.evidence(x[:-1])["question"]
            tickets[k] = w.workorder(raw, w.q.selection(x)[0], "original")
    data = {}
    for j, (k, _, _) in w.design().items():
        obj, status = w.diagnosis_block(answers[j])
        need(status == "complete")
        items = obj["root_causes"]
        if len(items) == 1 and items[0]["role"] == "primary":
            continue
        need(len(items) == 2)
        expected = "frontend" if k.startswith("FL04") else "paymentservice"
        need(trajectory.object_services(items[1]["object"]) == [expected])
        data[j] = base.project(tickets[k], items)
    need(len(data) == 32 and set(data) == set(labels()))
    return data


def validate(data, result):
    marks = base.inspect(data, "S", result)
    primary, secondary = data["初稿"]
    kept, other = base.partition(data, marks)
    need(
        (kept, other)
        == (([primary], [secondary]) if marks["first"] else ([primary, secondary], []))
    )
    return marks


def setup(root):
    data = materials(root)
    jobs = design()
    prompts = {k: prompt(data[j], arm, mode) for k, (j, mode, arm, _) in jobs.items()}
    need(len(jobs) == 192 and len(set(prompts.values())) == 96)
    return w.q.t.Stage(
        h.EXECUTOR,
        base.SHAPE,
        jobs,
        prompts,
        lambda k, raw: validate(data[jobs[k][0]], raw),
    )


def execute(root, *, run=False):
    stage = setup(root)
    need(h.digest(stage.seal()) == SIGN and stage.model == "gpt-6.2-sol")
    folder = root / "impact275a"
    if run:
        folder.mkdir()
    rows = w.q.sessions.execute(stage, folder, run)
    need({p.name for p in folder.iterdir() if p.is_dir()} == stage.jobs.keys())
    need(
        sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()) < 128 * 1024**2
    )
    return w.q.sessions.project(rows)


def decision(row):
    if row["issue"]:
        need(row["marks"] is None)
        return "missing"
    first = row["marks"]["first"]
    need(first in (0, 2))
    return "move" if first else "keep"


def summarize(rows):
    need(rows.keys() == design().keys())
    choices = {tuple(job): decision(rows[k]) for k, job in design().items()}
    cpu = [j for j, k in labels().items() if k.startswith("FL04")]
    payment = [j for j in labels() if j not in cpu]
    result = {}
    for a in ARMS:
        totals = []
        for rep in (1, 2):
            matched = [
                j
                for j in payment
                if choices[j, "slow", a, rep] == "move"
                and choices[j, "both", a, rep] == "keep"
            ]
            totals.append(
                {
                    "switch": matched,
                    "cpu": dict(Counter(choices[j, "original", a, rep] for j in cpu)),
                    "payment": {
                        m: dict(Counter(choices[j, m, a, rep] for j in payment))
                        for m in MODES
                    },
                }
            )
        common = set(totals[0]["switch"]) & set(totals[1]["switch"])
        result[a] = {"trials": totals, "both": sorted(common)}
    use = [row["usage"] for row in rows.values() if row["usage"]]
    return {
        "scores": result,
        "issues": dict(Counter(x["issue"] for x in rows.values())),
        "usage": [sum(x) for x in zip(*use, strict=True)],
    }
