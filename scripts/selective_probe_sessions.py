"""R313. Separate the operator's routing decision from the original R287 handoff prompts."""

from scripts import selective_probe_audit as audit
from scripts import ticket_probe_archive as source
from scripts import ticket_probe_review as base

CASES, need, h = audit.CASES, audit.need, audit.h
SEED = 202612313
RULE = "ffc1da0d3d1187fde976bba526b8f6da12eed5295241ccbfb4e1c42453aa9fbb"
FRESH = "isolated313"
REVIEW = "review313"
GRADE = "grade313"


def rule():
    return h.digest(
        [
            base.REQUEST,
            base.LEGEND,
            base.SHAPE,
            base.grade.INSTRUCTIONS,
            base.grade.SHAPE,
            h.get(base.grade.RULES),
            [base.grade._truth(k) for k in CASES],
            h.EXECUTOR,
            h.EDITOR,
            "high",
            SEED,
        ]
    )


def project(paper):
    healthy = paper["baseline"]
    source.check_rows(healthy["rows"])
    return {
        **source.projection(paper),
        "baseline": {"rows": healthy["rows"], "interval_s": healthy["interval_s"]},
        "absent": paper["absent"],
        "choices": paper["choices"],
        "before": paper["before"],
    }


def generate(papers):
    need(rule() == RULE and h.EXECUTOR == "gpt-6.2-sol" and h.EDITOR == "gpt-6.3-astra")
    handoff = {
        k: {f: p[f] for f in ("ticket", "answer", "probe")} for k, p in papers.items()
    }
    stage = base.reviews(handoff, cases=CASES, seed=SEED)
    need(len(stage.jobs) <= 36)
    return stage


def freeze(papers):
    stage = generate(papers)
    return {
        "inputs": h.digest(stage.seal()),
        "rule": RULE,
        "runner": audit.RUNNER,
        "observations": {k: project(papers[k]) for k in CASES},
        "assignments": stage.jobs,
    }


def disk(root):
    used = sum(
        f.stat().st_size
        for n in (FRESH, REVIEW, GRADE)
        for f in (root / n).rglob("*")
        if f.is_file()
    )
    need(used < 512 * 1024**2)
    return used


def session(stage, folder, *, run):
    rows = base.sessions.execute(stage, folder, run)
    raw = base.readback(stage, folder, rows)
    return raw, base.sessions.project(rows)


def review(root, lock, *, run=False):
    disk(root)
    papers = audit.complete(root / FRESH)
    need(freeze(papers) == lock)
    stage = generate(papers)
    output, rows = session(stage, root / REVIEW, run=run)
    answers = {
        (k, "original", 1): x["answer"] for k, x in papers.items() if x["answer"]
    }
    answers.update({k: v["report"] for k, v in output.items()})
    disk(root)
    return rows, answers


def grading(answers):
    need(rule() == RULE)
    jobs = base.grades(answers, cases=CASES, seed=SEED)
    need(len(jobs.jobs) == len(answers) * 2 <= 84)
    return jobs


def execute(root, lock, *, run=False):
    revisions, answers = review(root, lock)
    stage = grading(answers)
    _, grades = session(stage, root / GRADE, run=run)
    disk(root)
    return {
        "seal": h.digest(stage.seal()),
        "jobs": stage.jobs,
        "reports": [
            {"job": list(key), "roots": source.labels(answers[key])}
            for key in sorted(answers)
        ],
        "reviews": revisions,
        "grades": grades,
    }
