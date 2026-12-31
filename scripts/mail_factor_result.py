"""R367. Separate verdicts on final diagnoses and on prior-error explanations."""

import json

from scripts import mail_factor as study
from scripts import mail_factor_reason as reader
from scripts import mail_factor_score as tally

h, need, q, s = study.h, study.need, study.q, study.s
DOC = study.DOC.with_name("MAIL_FACTOR.json")
SEALED = "5c6a1c5e2c9129b651a40299f86c358757009c161c2ea985a954f396e801abc5"
DIGEST = "33750573dfda87a0868fc806dbd42d6c7f0fdf31fbe9178fd4cc0459d44df933"


def assessments(paper, raw):
    # Only final answers enter the V4 packet. Quote/decision readers see no final answer.
    answers = {("original", 1): paper["answer"]}
    answers.update({k: v["report"] for k, v in raw.items()})
    need(set(raw) <= {(a, i) for a in study.ARMS for i in (1, 2)})
    jobs = study.order(answers, study.SEED + 1)
    grades = q.t.Stage(
        h.EDITOR,
        q.grade.SHAPE,
        jobs,
        {j: q.grade.prompt(study.CASE, answers[a, i]) for j, (a, i, _) in jobs.items()},
        lambda _, v: q.grade.inspect(study.CASE, v),
    )
    prompts = study.arguments(paper)
    panels = {
        a: json.loads(t.removeprefix(q.REQUEST))["附表"] for a, t in prompts.items()
    }
    lines = paper["answer"].split("\n")
    context = {str(i): lines[i - 1] for i in study.EVIDENCE}
    proof = {
        k: {name: v[name] for name in ("quote", "action", "basis", "references")}
        for k, v in raw.items()
    }
    ordering = study.order(proof, study.SEED + 2)
    reasons = q.t.Stage(
        h.EDITOR,
        reader.SHAPE,
        ordering,
        {
            j: reader.prompt(proof[a, i], panels[a], context)
            for j, (a, i, _) in ordering.items()
        },
        lambda j, v: reader.inspect(v, proof[tuple(ordering[j][:2])]),
    )
    return grades, reasons, answers


def capture(root):
    p, raw, reviews = study.reviews(root)
    grades, reasons, answers = assessments(p, raw)
    package = {
        "input": study.DIGEST,
        "reviews": reviews,
        "labels": [
            {"job": list(k), "roots": s.audit.archived.labels(v)}
            for k, v in sorted(answers.items())
        ],
        "jobs": grades.jobs,
        "reason_jobs": reasons.jobs,
        "seals": {
            key: v.seal() for key, v in (("grades", grades), ("reasons", reasons))
        },
    }
    return package, grades, reasons


def execute(root, *, run=False):
    study.bound(root)
    package, grades, reasons = capture(root)
    need(h.digest(package) == SEALED)
    out = {}
    folder = root / study.FOLDER
    for name, stage in (("grades", grades), ("reasons", reasons)):
        _, out[name] = s.play(stage, folder / name, run)
        study.bound(root)
    return {**package, **out}


def score(data):
    lock = study.verified()
    need(data["input"] == study.DIGEST)
    need(
        h.digest({k: v for k, v in data.items() if k not in ("grades", "reasons")})
        == SEALED
    )
    valid = [
        tuple(lock["order"][j]) for j, r in data["reviews"].items() if not r["issue"]
    ]
    need(data["jobs"] == study.order([*valid, ("original", 1)], study.SEED + 1))
    need(data["reason_jobs"] == study.order(valid, study.SEED + 2))
    need(
        all(
            x["model"] == h.EDITOR and x["effort"] == "high"
            for x in data["seals"].values()
        )
    )
    need({tuple(x["job"]) for x in data["labels"]} == set(valid) | {("original", 1)})
    return tally.score(lock, data)


def readback(root):
    data = execute(root)
    return {"data": data, "summary": score(data)}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    need(score(obj["data"]) == obj["summary"])
    return obj["summary"]


if __name__ == "__main__":
    result = verified()
    for arm, row in result["groups"].items():
        print(arm, row["counts"])
    print(result["cost"], result["checks"], result["advance"])
