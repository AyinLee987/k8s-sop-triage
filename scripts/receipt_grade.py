"""R370. Blindly grade sealed final submissions and retain both independent votes."""

from random import Random

from scripts import history_revision_score as revision
from scripts import jitter_sessions as old
from scripts import priority_review_score as paired

h, q, need = old.h, old.q, old.need
CASES = ("FV03", "FV07")
ARMS = ("A", "B", "C")
SEED = 202612370
FOLDER = "receipt370"


def _order(keys):
    rng = Random(SEED)
    keys = sorted(keys)
    rows = []
    for judge in (1, 2):
        rows.extend([case, arm, judge] for case, arm in rng.sample(keys, len(keys)))
    return q.t.numbered(rows)


def stage(answers):
    need(answers.keys() == {(k, a) for k in CASES for a in ARMS})
    need(all(v is None or (type(v) is str and v.strip()) for v in answers.values()))
    jobs = _order(k for k, v in answers.items() if v is not None)
    prompts = {j: q.grade.prompt(k, answers[k, a]) for j, (k, a, _) in jobs.items()}
    return q.t.Stage(
        h.EDITOR,
        q.grade.SHAPE,
        jobs,
        prompts,
        lambda j, answer: q.grade.inspect(jobs[j][0], answer),
    )


def assess(root, answers, *, expected, run=False):
    task = stage(answers)
    seal = task.seal()
    need(h.digest(seal) == expected)
    folder = root / FOLDER
    if run:
        need(not folder.exists())
        folder.mkdir()
    rows = q.sessions.execute(task, folder, run) if task.jobs else {}
    return {"jobs": task.jobs, "grades": q.sessions.project(rows), "seal": seal}


def _panel(case, arm, table):
    votes = [table.get((case, arm, r)) for r in (1, 2)]
    verdicts = paired.paired_verdicts(case, [votes], copies=1)
    for i, cause in enumerate(verdicts["causes"]):
        cause["undecided"] = paired.verdict(
            [v["causes"][i][1] == "如实未定" if v else None for v in votes]
        )
    return {
        "submitted": (case, arm, 1) in table,
        "votes": votes,
        "disagreement": None not in votes and votes[0] != votes[1],
        **{
            k: verdicts[k] for k in ("success", "strict", "causes", "extras", "missing")
        },
    }


def _change(before, after):
    if "missing" in (before, after):
        return "missing"
    if "split" in (before, after):
        return "split"
    return "same" if before == after else "gain" if after == "yes" else "loss"


def _comparison(before, after):
    a, b = before["extras"], after["extras"]
    if None in a or None in b:
        extra = "missing"
    elif a[0] != a[1] or b[0] != b[1]:
        extra = "split"
    else:
        extra = "same" if a == b else "added" if b[0] > a[0] else "removed"
    return {
        **{k: _change(before[k], after[k]) for k in ("success", "strict")},
        "causes": [
            {k: _change(x[k], y[k]) for k in x}
            for x, y in zip(before["causes"], after["causes"], strict=True)
        ],
        "extra": extra,
    }


def summary(data):
    jobs, grades, seal = data["jobs"], data["grades"], data["seal"]
    need(seal["model"] == h.EDITOR and seal["effort"] == "high")
    need(seal["shape"] == h.digest(q.grade.SHAPE))
    keys = {(k, a) for k, a, _ in jobs.values()}
    need(keys <= {(k, a) for k in CASES for a in ARMS})
    need(jobs == _order(keys) and jobs.keys() == grades.keys())
    cost = revision.cost(grades)
    table = {tuple(job): grades[j]["marks"] for j, job in jobs.items()}
    cases = {k: {a: _panel(k, a, table) for a in ARMS} for k in CASES}
    counts = {}
    for a in ARMS:
        rows = [cases[k][a] for k in CASES]
        counts[a] = {
            "submitted": sum(r["submitted"] for r in rows),
            "unsubmitted": sum(not r["submitted"] for r in rows),
            "missing_votes": sum(r["missing"] for r in rows if r["submitted"]),
            "disagreement": sum(r["disagreement"] for r in rows),
            **{
                field: sum(r[field] == "yes" for r in rows)
                for field in ("success", "strict")
            },
        }
    return {
        "cases": cases,
        "counts": counts,
        "comparisons": {
            f"{new}_{base}": {
                k: _comparison(row[base], row[new]) for k, row in cases.items()
            }
            for new, base in (("C", "B"), ("B", "A"))
        },
        "cost": {
            "calls": len(jobs),
            "valid": 0,
            "input": 0,
            "output": 0,
            "cache": 0,
            "unknown": 0,
            **cost,
        },
    }
