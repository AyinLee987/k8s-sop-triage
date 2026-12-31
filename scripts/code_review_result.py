"""R406. Match only a complete closed registration ledger to the pinned targets."""

import re

from scripts import code_review_run as run
from scripts import code_review_score as scorer

source, h, need = run.t.source, run.h, run.need
DOC = run.DOC.with_name("CODE_REVIEW_RESULT.json")
DIGEST = "d9cfcbc9803b371e618b6ca62dace50297d7c3520923e7ad622616a704763355"


def labels(d, reader):
    names, table = source.index(reader, ["root_cause_service", "fault"])
    need(h.digest(names) == d["order"])
    return {
        k: {
            "service": table.at[stem, "root_cause_service"],
            "fault": table.at[stem, "fault"],
        }
        for k, stem in names.items()
    }


def report(d, replies, usage, truth):
    need(
        all(
            source.tt.SERVICE.fullmatch(v["service"])
            and re.fullmatch("[A-Za-z0-9_-]+", v["fault"])
            for v in truth.values()
        )
    )
    s = scorer.score(d["services"], d["pages"], replies, truth)
    need(s["eligible"] == usage["total"] and s["valid"] == usage["valid"])
    return {
        "sources": [run.DIGEST, source.DIGEST],
        "usage": usage,
        "labels": truth,
        "score": s,
    }


def collect(reader=None):
    replies, usage = run.verified()
    d = source.verified()
    reader = reader if reader is not None else source.Reader()
    return report(d, replies, usage, labels(d, reader))


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    need(d == report(source.verified(), *run.verified(), d["labels"]))
    return d


if __name__ == "__main__":
    result = verified()
    s = result["score"]
    print(result["usage"])
    print(s["n"], s["eligible"], s["valid"], s["gate"])
    print(s["send"])
    for row in [s["hold"], *s["removed"].values()]:
        print(row["n"], row["k"], len(row["selectable_wrong"]), row["checks"])
        print({m: len(row[m]["caught"]) for m in ("primary", "gap", "supported")})
        print(row["random"], row["stratified"])
