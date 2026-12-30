"""R290. Cross a generic endpoint request with three evidence levels on the same five receipts."""

from __future__ import annotations

from random import Random

from scripts import ticket_probe_archive as old

v, h, need = old.q, old.h, old.need
CASES = v.CASES
ARMS = ("A", "A+", "B", "B+", "C", "C+")
CUE = "涉及调用路径时，请明确现有证据支持异常在哪一端，说明依据。无法区分时保留未定。"
REVIEW = "64cf63f00c31ecc824cbe72a2c57e2fbde707235b3b7de87b6fcb8a50d8efc76"
GRADE = "fda4a48ac5d33afc87b0659eadf274992479bfc3ba8bfef60f6dcec99c700fe9"
SEED = 2026123290


def dispatches():
    rng = Random(SEED)
    jobs = []
    for repeat in (1, 2):
        orders = {k: rng.sample(ARMS, len(ARMS)) for k in CASES}
        for i in range(len(ARMS)):
            jobs.extend(
                [k, orders[k][i], repeat] for k in rng.sample(CASES, len(CASES))
            )
    return v.t.numbered(jobs)


def prompt(paper, arm):
    need(arm in ARMS)
    base = v.prompt(paper, arm[0])
    need(CUE not in base and base.startswith(v.REQUEST + "\n"))
    if arm.endswith("+"):
        base = v.REQUEST + "\n" + CUE + base[len(v.REQUEST) :]
    h.safe(base)
    return base


def reviews(papers):
    need(set(papers) == set(CASES))
    variants = {(k, a): prompt(papers[k], a) for k in CASES for a in ARMS}
    for (k, a), text in variants.items():
        need(text.replace("\n" + CUE, "") == variants[k, a[0]])
    jobs = dispatches()
    prompts = {j: variants[k, a] for j, (k, a, _) in jobs.items()}
    need(len(jobs) == 60 and len(set(prompts.values())) == 30)

    def parse(j, raw):
        k, a, _ = jobs[j]
        return v.inspect(papers[k], a[0], raw)

    return v.t.Stage(h.EXECUTOR, v.SHAPE, jobs, prompts, parse)


def setup(root):
    papers = v.audit.complete(root / "isolated287")
    need(h.digest(v.reviews(papers).seal()) == v.REVIEW)
    old.check()
    return reviews(papers)


def grades(reports):
    keys = sorted(reports)
    need(set(keys) <= {tuple(row) for row in dispatches().values()})
    rng = Random(SEED + 1)
    jobs = v.t.numbered(
        [[*key, r] for r in (1, 2) for key in rng.sample(keys, len(keys))]
    )
    need(0 < len(jobs) == len(keys) * 2 <= 120)
    prompts = {
        j: v.grade.prompt(k, reports[k, a, n]["report"])
        for j, (k, a, n, _) in jobs.items()
    }
    return v.t.Stage(
        h.EDITOR,
        v.grade.SHAPE,
        jobs,
        prompts,
        lambda j, raw: v.grade.inspect(jobs[j][0], raw),
    )


def grid(reviews, jobs, results):
    order = dispatches()
    need(order.keys() == reviews.keys() and jobs.keys() == results.keys())
    for table in (reviews, results):
        need(all(bool(r["issue"]) == (r["marks"] is None) for r in table.values()))
    requested = {
        (*task, r)
        for j, task in order.items()
        if not reviews[j]["issue"]
        for r in (1, 2)
    }
    need(
        len(requested) == len(jobs)
        and requested == {tuple(task) for task in jobs.values()}
    )
    values = {case: {a: [[None, None], [None, None]] for a in ARMS} for case in CASES}
    for j, (k, a, n, i) in jobs.items():
        values[k][a][n - 1][i - 1] = results[j]["marks"]
    return values


def disk(root):
    used = sum(
        p.stat().st_size
        for name in ("cue290", "judge290")
        for p in (root / name).rglob("*")
        if p.is_file()
    )
    need(used < 256 * 1024**2)
    return used


def receive(root, stage, run, *, judge=False):
    name, identifier, model = (
        ("judge290", GRADE, "gpt-6.3-astra")
        if judge
        else ("cue290", REVIEW, "gpt-6.2-sol")
    )
    need(h.digest(stage.seal()) == identifier and stage.model == model)
    folder = root / name
    disk(root)
    if run:
        folder.mkdir()
    rows = v.sessions.execute(stage, folder, run)
    raw = v.readback(stage, folder, rows)
    disk(root)
    return raw, v.sessions.project(rows)


def review(root, *, run=False):
    return receive(root, setup(root), run)


def execute(root, *, run=False):
    reports, rows = review(root)
    stage = grades(reports)
    raw, results = receive(root, stage, run, judge=True)
    return grid(rows, stage.jobs, results), raw, results
