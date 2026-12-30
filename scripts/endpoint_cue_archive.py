"""R290. Recompute the paired scores from public projections and the R287 probe tables."""

from __future__ import annotations

from pathlib import Path
from random import Random

from scripts import endpoint_cue as q
from scripts import endpoint_cue_score as score

h, need = q.h, q.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "ENDPOINT_CUE.json"
DIGEST = "792281fefdc5f85f4079d6abf43c5d8588a7dd7d283808ae73d92d590e9dcf9d"


def _claims(records, delivered):
    """Only structured service, role and mechanism labels survive projection."""
    need(type(records) is list and len(records) == len(delivered))
    seen = set()
    for row in records:
        need(type(row) is dict and row.keys() == {"task", "roots"})
        task = row["task"]
        need(type(task) is list and len(task) == 3 and type(task[2]) is int)
        need(task[0] in q.CASES and task[1] in q.ARMS)
        key = tuple(task)
        need(key in delivered and key not in seen)
        seen.add(key)
        roots, mark = row["roots"], delivered[key]
        if roots is None:
            need("roots" not in mark)
            continue
        need(type(roots) is list)
        for root in roots:
            need(type(root) is list and len(root) == 3)
            services, role, kind = root
            need(
                type(services) is list
                and all(type(s) is str and s in q.old.SERVICES for s in services)
            )
            need(services == sorted(set(services)))
            need(
                role in ("primary", "secondary", None) and kind in (*q.old.KINDS, None)
            )
        if "roots" in mark:
            need(len(roots) == mark["roots"] and all(r[1] is not None for r in roots))
            need(sum(r[1] == "secondary" for r in roots) == mark.get("secondary"))


def _grade_jobs(delivered):
    # Replay q.grades' exact shuffle without recreating any private prompts.
    keys = sorted(delivered)
    rng = Random(q.SEED + 1)
    return q.v.t.numbered(
        [[*key, r] for r in (1, 2) for key in rng.sample(keys, len(keys))]
    )


def derive(data):
    """Audit the dispatch order, references, claims and two vote slots per draft."""
    cases = q.old.check()["cases"]
    jobs, reviews = data["review_jobs"], data["review"]
    need(jobs == q.dispatches() and jobs.keys() == reviews.keys())
    delivered = {}
    for j, task in jobs.items():
        k, arm, n = task
        need(type(n) is int)
        row = reviews[j]
        mark = row["marks"]
        need(bool(row["issue"]) == (mark is None))
        if mark is None:
            continue
        available = (
            {f"E{i:02}" for i, _ in enumerate(cases[k]["probe"]["rows"], 1)}
            if arm[0] != "A"
            else set()
        )
        need(type(mark) is dict and "refs" in mark)
        refs = mark["refs"]
        # None records an invalid citation in the original answer. Never turn it into [].
        if refs is not None:
            need(type(refs) is list and all(type(r) is str for r in refs))
            need(len(refs) == len(set(refs)) and set(refs) <= available)
        delivered[tuple(task)] = mark
    _claims(data["claims"], delivered)
    grade_jobs = data["grade_jobs"]
    need(grade_jobs == _grade_jobs(delivered))
    need(all(type(n) is int and type(i) is int for _, _, n, i in grade_jobs.values()))
    return score.summarize(q.grid(reviews, grade_jobs, data["grade"]))


def recover(root):
    """Read the sealed sessions, keeping projected marks and omitting both sets of texts."""
    reports, revs = q.review(root)
    marks, _, grades = q.execute(root)
    data = {
        "review_jobs": q.dispatches(),
        "review": revs,
        "grade_jobs": q.grades(reports).jobs,
        "grade": grades,
        "claims": [
            {"task": list(key), "roots": q.old.labels(report["report"])}
            for key, report in sorted(reports.items())
        ],
        "usage": {
            "review": q.old.usage.costs(root / "cue290", revs),
            "grade": q.old.usage.costs(root / "judge290", grades),
        },
        "summary": score.summarize(marks),
    }
    need(derive(data) == data["summary"])
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and derive(data) == data["summary"])
    return data


if __name__ == "__main__":
    print(h.encode(check()["summary"]["totals"]))
