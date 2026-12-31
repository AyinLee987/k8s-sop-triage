"""R365. Seal the pre-review decision, replay all eligible reviews, and blind grade."""

from random import Random

from scripts import jitter_sessions as old
from scripts import skip_live_audit as audit

h, need, q = old.h, old.need, old.q
SEED = 202612365
FOLDER = "skip365"
CASES = audit.CASES


def rules():
    need(h.EXECUTOR == "gpt-6.2-sol" and h.EDITOR == "gpt-6.3-astra")
    need(old.s.rule() == old.s.RULE)
    return h.digest(
        [
            SEED,
            old.s.RULE,
            old.p.p.NOTE,
            old.TCP_NOTE,
            [q.grade._truth(k) for k in CASES],
            audit.skip.DIGEST,
        ]
    )


def reorder(keys, seed):
    rng = Random(seed)
    names = sorted(keys)
    return q.t.numbered(
        [[*item, i] for i in (1, 2) for item in rng.sample(names, len(names))]
    )


def revisions(papers):
    need(set(papers) == set(CASES))
    jobs = reorder([(k, "G") for k in CASES if papers[k]["eligible"]], SEED)
    texts = {j: old.prompt(papers[k], "G") for j, (k, _, _) in jobs.items()}
    return q.t.Stage(
        h.EXECUTOR,
        q.SHAPE,
        jobs,
        texts,
        lambda j, v: q.inspect(papers[jobs[j][0]], "C", v),
    )


def freeze(papers):
    stage = revisions(papers)
    return {
        "cases": {k: audit.project(papers[k]) for k in CASES},
        "order": stage.jobs,
        "review": h.digest(stage.seal()),
        "rules": rules(),
        "runner": audit.RUNNER,
        "operator": audit.OPERATOR,
    }


def grades(answers):
    eligible = {
        (k, a, i) for k in CASES for a, i in (("original", 1), ("G", 1), ("G", 2))
    }
    need(set(answers) <= eligible)
    jobs = reorder(answers, SEED + 1)
    texts = {j: q.grade.prompt(k, answers[k, a, i]) for j, (k, a, i, _) in jobs.items()}
    return q.t.Stage(
        h.EDITOR,
        q.grade.SHAPE,
        jobs,
        texts,
        lambda j, v: q.grade.inspect(jobs[j][0], v),
    )


def storage(root):
    size = sum(
        x.stat().st_size
        for name in (FOLDER, audit.FOLDER)
        for x in (root / name).rglob("*")
        if x.is_file()
    )
    need(size < 512 * 1024**2)
    return size


def play(stage, folder, run):
    if not stage.jobs:
        need(not folder.exists())
        return {}, {}
    need(not run or not folder.exists())
    if run:
        folder.parent.mkdir(exist_ok=True)
    return old.s.session(stage, folder, run=run)


def review(root, lock, *, run=False):
    storage(root)
    papers = audit.complete(root / audit.FOLDER)
    need(freeze(papers) == lock)
    stage = revisions(papers)
    raw, rows = play(stage, root / FOLDER / "reviews", run)
    answers = {
        (k, "original", 1): v["answer"] for k, v in papers.items() if v["answer"]
    }
    answers.update({job: v["report"] for job, v in raw.items()})
    storage(root)
    return rows, answers


def grade_inputs(root, lock):
    revisions_, answers = review(root, lock)
    target = grades(answers)
    return target, {
        "reviews": revisions_,
        "labels": [
            {"job": list(k), "roots": audit.archived.labels(answers[k])}
            for k in sorted(answers)
        ],
        "grade_digest": h.digest(target.seal()),
        "jobs": target.jobs,
    }


def execute(root, lock, *, run=False, expected=None):
    target, plan = grade_inputs(root, lock)
    if run or expected is not None:
        need(h.digest(plan) == expected)
    _, marks = play(target, root / FOLDER / "grades", run)
    storage(root)
    return {**plan, "grades": marks}
