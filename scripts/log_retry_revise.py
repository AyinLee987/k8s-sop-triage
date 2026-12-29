"""R234. Apply the frozen R201 post-review to fresh R233 reports, including timeouts.

Review and editing use only the original ticket and report. The original blind
grades are reused without exposing them to the reviewer or counting them twice.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from random import Random

from scripts import log_retry_grade as base
from scripts import log_retry_live as source
from triage.holmes_io import diagnosis_block

h, need, t, sessions = base.h, base.require, base.live, base.sessions
DOC = source.DOC.with_name("LOG_RETRY_REVISE.json")
DIGEST = "66b7f99313e0db6fcb94550fc55341fce0a7866aed4f8ae72af7577b2cd6201b"


def intake(lab):
    states, answers = base.intake(lab)
    tickets = {
        row["case"]: t.old.read_ticket(lab / row["slot"])
        for row in h.get(lab / "roster.json")
    }
    result = {}
    for s, (case, _) in base.identities().items():
        paper = result[s] = {"state": states[s]}
        if states[s] == "complete":
            text = answers[s]
            obj, status = diagnosis_block(text)
            need(status == "complete")
            paper.update(
                ticket=tickets[case],
                answer=text,
                list=obj["root_causes"],
                body=t.review.first.screen.strip_decision(text),
            )
    return result


def revised_jobs(routes):
    active = {s: a for s, a in routes.items() if any(a.values())}
    return t.numbered([row for row in t.grade_jobs(active).values() if row[1]])


def revision_stage(papers, routes):
    names = base.identities()
    jobs = revised_jobs(routes)
    inputs = {}
    for k, (s, move, _) in jobs.items():
        draft = t.edit.materialize(papers[s], move)
        for i in move:
            moved = papers[s]["list"][i - 1]
            need(moved["role"] == "secondary")
            need(h.encode({f: v for f, v in moved.items() if f != "role"}) in draft)
        inputs[k] = t.grade.prompt(names[s][0], draft)

    def decode(k, row):
        return t.grade.inspect(names[jobs[k][0]][0], row)

    return t.Stage(h.EDITOR, t.grade.SHAPE, jobs, inputs, decode)


def run_all(lab, runs, *, run=False):
    papers = intake(lab)
    if run:
        runs.mkdir()
    valid = {
        s: t.edit.secondaries(p) if p["state"] == "complete" else []
        for s, p in papers.items()
    }
    pre = t.initial(papers)
    sessions.lock(runs / "before.json", {"eligible": valid, "review": pre.seal()}, run)
    results = {}
    results["review"] = sessions.execute(pre, runs / "review", run)
    cues = t.read_cues(papers, pre, runs / "review", results["review"])
    results["editor"] = sessions.execute(t.editing(papers, cues), runs / "editor", run)
    actions = {k: row["marks"] or [] for k, row in results["editor"].items()}
    routes = t.decisions(valid, cues, actions)
    stage = revision_stage(papers, routes)
    need(
        len(results["review"]) <= 6
        and len(results["editor"]) <= 12
        and len(stage.jobs) <= 36
    )
    results["regrade"] = sessions.execute(stage, runs / "regrade", run)
    public = {phase: sessions.project(recs) for phase, recs in results.items()}
    public["elapsed_ms"] = {
        ph: sum(round(row["time"] * 1000) for row in recs.values())
        for ph, recs in results.items()
    }
    public["eligible"] = valid
    public["routes"] = routes
    sessions.lock(runs / "results.json", public, run)
    return public


def compare(before, after, metric="success"):
    need(before.keys() == after.keys())
    a = {s for s, v in before.items() if v and v[metric]}
    b = {s for s, v in after.items() if v and v[metric]}
    return {
        "base": len(a),
        "now": len(b),
        "gain": sorted(b - a),
        "loss": sorted(a - b),
        "unscored": sorted(s for s in before if not before[s] or not after[s]),
    }


def routes_for(states, data):
    eligible = data["eligible"]
    need(set(eligible) == set(states))
    cues = {s: [] for s in states}
    slots = sorted(s for s in states if states[s] == "complete")
    Random(t.SEED).shuffle(slots)
    need(list(data["review"]) == list(t.numbered(slots)))
    for s, row in zip(slots, data["review"].values(), strict=True):
        for part, i, span in row["marks"] or []:
            if span is not None and (part == "body" or i in eligible[s]):
                cues[s].append({"section": part, "index": i})
    need(all(not eligible[s] for s in states if states[s] != "complete"))
    actions = {k: row["marks"] or [] for k, row in data["editor"].items()}
    routes = t.decisions(eligible, cues, actions)
    need(routes == data["routes"])
    return routes


def summarize(original, data):
    base.summarize(original)
    states = original["papers"]
    names = base.identities()
    cost = {p: base.prior.cost(data[p]) for p in ("review", "editor", "regrade")}
    routes = routes_for(states, data)
    jobs = revised_jobs(routes)
    need(jobs.keys() == data["regrade"].keys())
    marks = {}
    for k, (s, rep) in base.jobs(states).items():
        marks[s, (), rep] = base.prior.judge(names[s][0], original["grade"][k]["marks"])
    for k, (s, move, rep) in jobs.items():
        marks[s, tuple(move), rep] = base.prior.judge(
            names[s][0], data["regrade"][k]["marks"]
        )
    comparisons = []
    for rep in (1, 2):
        groups = {
            a: {s: marks.get((s, tuple(route[a]), rep)) for s, route in routes.items()}
            for a in ("O", "A", "D", "E")
        }
        comparisons.append(
            {
                metric: {a: compare(groups["O"], v, metric) for a, v in groups.items()}
                for metric in ("success", "strict")
            }
        )
    return {
        "cost": cost,
        "routes": routes,
        "comparisons": comparisons,
        "changed_drafts": len(jobs) // 2,
    }


def check():
    original, data = h.get(source.DOC), h.get(DOC)
    need(h.digest(original) == source.DIGEST and h.digest(data) == DIGEST)
    source.summarize(original)
    return summarize(original["judgment"], data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("lab", "original", "runs"):
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args()
    if any(vars(args).values()):
        need(all(vars(args).values()))
        need(source.recover(args.lab, args.original) == h.get(source.DOC))
        need(run_all(args.lab, args.runs) == h.get(DOC))
    print(h.encode(check()))
