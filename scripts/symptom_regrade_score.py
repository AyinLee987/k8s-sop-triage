"""Report paired V4 gains and losses separately for each reading, edit pass and cohort."""

from __future__ import annotations

import argparse
from pathlib import Path

from scripts import symptom_regrade as g

h, need, prior = g.h, g.need, g.prior
DOC = prior.ROOT / "SYMPTOM_REGRADE.json"
DIGEST = "ef85e0c3f65dc3498f538dbd7232c6b63452671ae32a5dc70474b85e316b9efd"


def scores(new):
    ids, marks, _ = g.archive()
    jobs = g.design(g.plans(), marks)
    need(new.keys() == jobs.keys())
    prior.cost(new)
    for k, (s, m, rep) in jobs.items():
        key = s, tuple(m), rep
        need(key not in marks)
        marks[key] = prior.judge(ids[s], new[k]["marks"])
    return marks


def compare(plans, marks, arm, rep, cohort, ref="O"):
    need(cohort in ("H", "N") and rep in (1, 2))

    def group(a):
        return {
            s: marks[s, tuple(row[a]), rep]
            for s, row in plans.items()
            if s.startswith(cohort)
        }

    before, after = group(ref), group(arm)
    return {
        metric: prior.compare(before, after, metric) for metric in ("success", "strict")
    }


def summarize(new):
    plans = g.plans()
    marks = scores(new)
    counts = {
        p: sum(
            len(v) for s, v in prior.variants.variants(plans).items() if s.startswith(p)
        )
        for p in "NH"
    }
    per = {}
    for p in counts:
        per[p] = []
        for rep in (1, 2):
            both = {a: compare(plans, marks, a, rep, p) for a in g.review.ARMS}
            diffs = {
                a + "-" + b: compare(plans, marks, a, rep, p, b)
                for i in ("1", "2")
                for a, b in (("C" + i, "A" + i), ("C" + i, "B" + i))
            }
            per[p].append({"vs_original": both, "contrasts": diffs})
    return {"versions": counts, "new": prior.cost(new), "per_read": per}


def check():
    new = h.get(DOC)
    need(h.digest(new) == DIGEST)
    return summarize(new)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.root:
        need(g.execute(args.root.resolve()) == h.get(DOC))
    print(h.encode(check()))
