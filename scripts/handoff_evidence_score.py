"""R255. Reuse R253 item labels and compare paired changes against an exact repeat."""

from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path

from scripts import handoff_evidence_review as trial
from scripts import handoff_scope_score as scoring

h, need = trial.h, trial.need
DOC = scoring.DOC.with_name("HANDOFF_EVIDENCE_REVIEW.json")
DIGEST = "ff5615f9107b9d78ec1b646538a748e4a2bf5da8dce27e1224cf891464c08f7b"
ARMS = ("unchanged", "all", *trial.ARMS)


def compare(previous, current):
    _, groups = scoring.labels()
    for data in (previous, current):
        need(len(data["reads"]) == 2)
    out = []
    for i, (p, c) in enumerate(zip(previous["reads"], current["reads"], strict=True)):
        baseline = p["results"]["F"]
        again = c["results"]["F"]
        shift = {
            key: scoring.compare(groups["old"], baseline, again, key)
            for key in ("first", "known", "full")
        }
        changes = sorted(
            s
            for s in groups["old"]
            if baseline[s]["valid"]
            and again[s]["valid"]
            and baseline[s]["action"] != again[s]["action"]
        )
        out.append({"round": i + 1, "changes": changes, "paired": shift})
    return out


def score(rows):
    truth, groups = scoring.labels()
    groups.pop("new")
    old = {k: v for k, v in truth.items() if k in groups["old"]}
    need(old.keys() == trial.slots().keys())
    return scoring.evaluate(
        rows, trial.design(), old, groups, ARMS, trial.PAIRS, ("old",)
    )


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    result = score(data)
    result["drift"] = compare(scoring.check(), result)
    return result


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    opts = p.parse_args()
    if opts.root:
        need(trial.execute(opts.root.resolve()) == h.get(DOC))
    data = check()
    print(h.encode(data["cost"]))
    for reading in data["reads"]:
        print(h.encode(reading["totals"]["old"]))
    print(h.encode(data["drift"]))
