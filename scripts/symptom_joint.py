"""R246. Enumerate the V4 score of every reversible single and paired secondary withdrawal."""

from __future__ import annotations

from itertools import combinations
from random import Random

from scripts import symptom_self_grade as prev

h, need, g, hg = prev.h, prev.need, prev.g, prev.hg
SEED = 2026123246
SIGN = "30751c502abc679757111366e1e1df485e9723096e3e5905a06215fe301477e4"


def variants(ix):
    need(ix in ([], [2], [2, 3]))
    return [p for size in range(len(ix) + 1) for p in combinations(ix, size)]


def all_versions():
    slots, _, _, _ = prev.score.previous.archive()
    out = {s: variants(ids) for s, ids in slots.items()}
    need(len(out) == 84 and sum(map(len, out.values())) == 137)
    return out


def design():
    old = prev.readings()
    versions = all_versions()
    rng = Random(SEED)
    todo = []
    for r in (1, 2):
        keys = {(s, m, r) for s, ms in versions.items() for m in ms}
        known = {k for k in old if k[2] == r}
        need(known <= keys and len(known) == 120)
        missing = sorted(keys - known)
        rng.shuffle(missing)
        todo.extend([s, list(m), r] for s, m, _ in missing)
    need(len(todo) == 34 and all(m for _, m, _ in todo))
    return g.t.numbered(todo)


def stage(root):
    need(prev.audit(root) == 222)
    paths = prev.locations()
    ids = g.archive()[0]
    papers = g.r.sources(root.parent / "v4-all-1221", root / "isolated233")
    papers.update(hg.symptom.hm.sources())
    jobs = design()
    prompts = {}
    for s, versions in all_versions().items():
        seen = set()
        case = ids.get(s, s[:4])
        for m in versions:
            if s in ids:
                answer = g.review.revised(papers[s], list(m))
            else:
                answer = hg.cross.paper_text(papers[s], list(m))
                if m:
                    need(answer == g.review.revised(papers[s], list(m)))
            prompt = g.t.grade.prompt(case, answer)
            need(prompt not in seen)
            seen.add(prompt)
            if (s, m, 1) in paths:
                for rep in (1, 2):
                    d = root / paths[s, m, rep]
                    need(
                        h.get(d / "input.json")
                        == {"model": h.EDITOR, "effort": "high", "prompt": prompt}
                    )
            else:
                prompts[s, m] = prompt
    need(len(prompts) == 17)
    inputs = {k: prompts[s, tuple(m)] for k, (s, m, _) in jobs.items()}

    def parse(k, x):
        s = jobs[k][0]
        return g.t.grade.inspect(ids.get(s, s[:4]), x)

    return g.t.Stage(h.EDITOR, g.t.grade.SHAPE, jobs, inputs, parse)


def execute(root, *, run=False):
    batch = stage(root)
    need(h.EDITOR == "gpt-6.3-astra" and batch.seal()["sign"] == SIGN)
    d = root / "joint246a"
    if run:
        d.mkdir()
    ledger = g.sessions.execute(batch, d, run)
    need({p.name for p in d.iterdir() if p.is_dir()} == batch.jobs.keys())
    need(sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) < 128 * 1024**2)
    return g.sessions.project(ledger)
