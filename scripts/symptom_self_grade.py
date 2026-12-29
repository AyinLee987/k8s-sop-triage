"""R245. Match final drafts after R244 to the archived V4 input, reading and score."""

from __future__ import annotations

import argparse
from pathlib import Path

from scripts import symptom_holds as holds
from scripts import symptom_regrade_score as grades
from scripts import symptom_self_score as score

h, need, g, hg = score.h, score.need, grades.g, holds.grade
ARMS = ("O", "B1", "I1", "I2", "S1", "S2", "Q1", "Q2")


def choices():
    score.check()
    rows = h.get(score.DOC)
    slots, groups, previous, _ = score.previous.archive()
    plans = {
        s: {"O": [], "B1": row["B1"], "Q1": row["Q1"] or [], "Q2": row["Q2"] or []}
        for s, row in previous.items()
    }
    for s, ix in slots.items():
        if not ix:
            plans[s] = {a: [] for a in ARMS}
    for k, (s, a, rep) in score.trial.design().items():
        initial = plans[s]["B1"]
        move = score.decision(slots[s], initial, a, rows[k]["marks"])
        plans[s][a + str(rep)] = initial if move is None else move
    need(len(plans) == 84 and all(set(row) == set(ARMS) for row in plans.values()))
    return groups, plans


def readings():
    grades.check()
    marks = grades.scores(h.get(grades.DOC))
    other = holds.versions()
    need(len(marks) == 122 and len(other) == 118 and not marks.keys() & other.keys())
    return {**marks, **other}


def locations():
    paths = {}

    def insert(folder, jobs, prefix=""):
        for k, (s, move, rep) in jobs.items():
            key = prefix + s, tuple(move), rep
            need(key not in paths)
            paths[key] = Path(folder) / k

    _, marks, old = g.archive()
    insert("grades200", g.prior.variants.design(old), "H")
    insert(
        "grading233a",
        {
            k: [s, [], rep]
            for k, (s, rep) in g.prev.base.jobs(
                h.get(g.prev.source.DOC)["judgment"]["papers"]
            ).items()
        },
        "N",
    )
    insert("revised234a/regrade", g.prev.revised_jobs(h.get(g.prev.DOC)["routes"]), "N")
    insert("symptom236a", g.design(g.plans(), marks))
    _, jobs, marks = hg.original()
    insert("grades203", jobs)
    insert("symptom239a", hg.design(hg.plans(), marks))
    need(paths.keys() == readings().keys())
    return paths


def audit(root):
    need(g.execute(root) == h.get(grades.DOC))
    need(hg.execute(root) == h.get(hg.DOC))
    need(score.trial.execute(root) == h.get(score.DOC))
    papers = g.r.sources(root.parent / "v4-all-1221", root / "isolated233")
    ids = g.archive()[0]
    other = hg.symptom.hm.sources()
    paths = locations()
    _, plans = choices()
    count = 0
    for s, edits in g.prior.variants.variants(plans).items():
        for move in edits:
            if s in ids:
                text = g.review.revised(papers[s], list(move))
                case = ids[s]
            else:
                text = hg.cross.paper_text(other[s], list(move))
                case = s[:4]
            original = g.t.grade.prompt(case, text)
            for rep in (1, 2):
                item = paths[s, tuple(move), rep]
                need(
                    h.get(root / item / "input.json")
                    == {"model": h.EDITOR, "prompt": original, "effort": "high"}
                )
                count += 1
    return count


def compare(plans, marks, group, rep, current, reference):
    def collect(arm):
        return {s: marks[s, tuple(plans[s][arm]), rep] for s in sorted(group)}

    before = collect(reference)
    after = collect(current)
    return {m: g.prior.compare(before, after, m) for m in ("success", "strict")}


def summarize():
    groups, plans = choices()
    marks = readings()
    result = {}
    for p, group in groups.items():
        result[p] = []
        for rep in (1, 2):
            summary = {a: compare(plans, marks, group, rep, a, "B1") for a in ARMS}
            pairs = {
                a + str(i) + "-" + b + str(i): compare(
                    plans, marks, group, rep, a + str(i), b + str(i)
                )
                for i in (1, 2)
                for a, b in ("SI", "IQ", "SQ")
            }
            result[p].append({"vs_initial": summary, "contrasts": pairs})
    return {
        "versions": sum(len(v) for v in g.prior.variants.variants(plans).values()),
        "per_read": result,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    out = summarize()
    if args.root:
        need(audit(args.root.resolve()) == out["versions"] * 2)
    print(h.encode(out))
