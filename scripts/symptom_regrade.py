"""R236. Match archived grade receipts to identical submissions, grade only new drafts."""

from __future__ import annotations

import hashlib
from random import Random

from scripts import symptom_review_score as review

r, h, need, prior = review.r, review.h, review.need, review.prior
prev, t, sessions = r.previous, r.t, r.sessions
ARCHIVE = "cf61c9a90f2c0f2d5efad71725a41c58044231ddab5fdb5624e35da55da0db35"
SIGN = "fab4247b38b760b7e685269103d3a026b1a2186bc8c9bdb27e2354df4a8cf57e"
SEED = 2026123236


def archive():
    rows = h.get(prior.ROOT / "HISTORY_REVISIONS.json")
    need(h.digest(rows) == ARCHIVE)
    _, cases, routes, scores, _ = prior.decode(rows)
    ids = {"H" + s: c[0] for s, c in cases.items()}
    ids.update({"N" + s: c for s, (c, _) in prev.base.identities().items()})
    marks = {("H" + s, m, rep): row for (s, m, rep), row in scores.items()}
    prev.check()
    original = h.get(prev.source.DOC)["judgment"]
    edits = h.get(prev.DOC)
    for k, (s, rep) in prev.base.jobs(original["papers"]).items():
        marks["N" + s, (), rep] = prior.judge(
            ids["N" + s], original["grade"][k]["marks"]
        )
    for k, (s, move, rep) in prev.revised_jobs(edits["routes"]).items():
        marks["N" + s, tuple(move), rep] = prior.judge(
            ids["N" + s], edits["regrade"][k]["marks"]
        )
    need(len(marks) == 108 and all(marks.values()))
    return ids, marks, routes


def old_command(folder):
    # The Codex desktop package changed between R200 and R233. Nothing is executed here.
    args = h.arguments(folder, h.EDITOR, False)
    args[0] = args[0].replace(
        "OpenAI.Codex_26.1218.14179.0_", "OpenAI.Codex_26.1218.6710.0_"
    )
    return args


def verify_history(folder, papers, ids, routes):
    cases = {s: ids["H" + s] for s in routes}
    jobs, inputs = prior.variants.generate(
        {s: papers["H" + s] for s in cases}, routes, cases
    )
    for k, (s, move, _) in jobs.items():
        p = review.revised(papers["H" + s], move)
        need(t.grade.prompt(cases[s], p) == inputs[k])
    verify_ledger(
        folder,
        cases,
        jobs,
        inputs,
        sessions.audit.GRADE,
        h.get(prior.ROOT / "HISTORY_REVISIONS.json")["grade"],
    )


def verify_ledger(folder, cases, jobs, inputs, grade, public):
    shape = t.grade.SHAPE
    need(h.digest([jobs, inputs]) == grade)
    need(
        h.get(folder / "freeze.json")
        == {
            "sign": grade,
            "shape": h.digest(shape),
            "model": h.EDITOR,
            "effort": "high",
        }
    )
    ledger = h.get(folder / "summary.json")
    need(ledger.keys() == jobs.keys() and sessions.project(ledger) == public)
    for k, (s, _, _) in jobs.items():
        d = folder / k
        need(
            h.get(d / "input.json")
            == {"prompt": inputs[k], "model": h.EDITOR, "effort": "high"}
        )
        need(h.get(d / "schema.json") == shape)
        log = h.get(d / "exit.json")
        need(
            log
            == {
                "args": h.digest(old_command(d)),
                "elapsed": ledger[k]["time"],
                "status": 0,
            }
        )
        raw = (d / "events.jsonl").read_bytes()
        need(hashlib.sha256(raw).hexdigest() == ledger[k]["sha"])
        dec = h.decode(raw, d, False)
        need(t.grade.inspect(cases[s], dec["result"]) == ledger[k]["marks"])
        u = dec["usage"]
        need(
            [u["input_tokens"], u["output_tokens"], u.get("cached_input_tokens", 0)]
            == ledger[k]["usage"]
        )


def plans():
    review.check()
    return {
        s: {a: move or [] for a, move in row.items()}
        for s, row in review.decisions(h.get(review.DOC)).items()
    }


def design(plans, marks, *, seed=SEED):
    rng = Random(seed)
    jobs = []
    for rep in (1, 2):
        rows = [
            [s, list(m), rep]
            for s, vs in sorted(prior.variants.variants(plans).items())
            for m in vs
            if (s, m, rep) not in marks
        ]
        rng.shuffle(rows)
        jobs.extend(rows)
    need(len(jobs) <= 64)
    return t.numbered(jobs)


def stage(root):
    lab = root.parent / "v4-all-1221"
    fresh = root / "isolated233"
    ids, marks, routes = archive()
    need(h.EDITOR == "gpt-6.3-astra")
    papers = r.sources(lab, fresh)
    need(review.recover(lab, fresh, root / "symptom235a") == h.get(review.DOC))
    verify_history(root / "grades200", papers, ids, routes)
    need(prev.source.recover(fresh, root / "grading233a") == h.get(prev.source.DOC))
    need(prev.run_all(fresh, root / "revised234a") == h.get(prev.DOC))
    jobs = design(plans(), marks)
    inputs = {
        k: t.grade.prompt(ids[s], review.revised(papers[s], move))
        for k, (s, move, _) in jobs.items()
    }

    def parse(k, x):
        return t.grade.inspect(ids[jobs[k][0]], x)

    return t.Stage(h.EDITOR, t.grade.SHAPE, jobs, inputs, parse)


def execute(root, *, run=False):
    batch = stage(root)
    need(batch.seal()["sign"] == SIGN)
    d = root / "symptom236a"
    if run:
        d.mkdir()
    ledger = sessions.execute(batch, d, run)
    need(batch.jobs.keys() == {p.name for p in d.iterdir() if p.is_dir()})
    need(sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) < 128 * 1024**2)
    return sessions.project(ledger)
