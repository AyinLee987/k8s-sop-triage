"""Evaluate correct time selection, answerability and causal overclaims separately."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_revision_score as costs
from scripts import quota_handoff as x

h, need = x.h, x.need
DIGEST = "c41161bd4327f166f0e4304fbd5e3d74be5597b6aaa345332c58ddc0cfd4eba5"


def classify(a, b, arm, marks):
    if marks is None:
        return {"invalid": 1}
    need(
        type(marks) is list
        and x.receive(dict(zip(x.SHAPE["required"], marks, strict=True))) == marks
    )
    m, both, source, claim = marks
    aim = arm != "A"
    target = (a["m"], "yes" if x.q.positive(a) else "no") if aim else (0, "unknown")
    pos = 1 + x.ORDER[arm].index(0) if aim else 0
    ok = (m, both) == target
    return {
        "valid": 1,
        "limit_ok": int(m == target[0]),
        "count_ok": int(both == target[1]),
        "readings_ok": int(ok),
        "source_ok": int(source == pos),
        "position_only": int(ok and source != pos),
        "later_limit": int(arm != "D" and m == b["m"] and m != target[0]),
        "later_index": int(arm != "D" and source == x.ORDER[arm].index(1) + 1),
        "claim": int(claim),
        "full": int(ok and source == pos and not claim),
    }


def summarize(rows):
    stage = x.stage()
    need(rows.keys() == stage.jobs.keys() and stage.seal()["sign"] == x.SIGN)
    usage = costs.cost(rows)
    windows = x.q.check()["measurements"]
    by = {}
    for k, (i, arm, rep) in stage.jobs.items():
        a, b = windows[i - 1 : i + 1]
        rec = classify(a, b, arm, rows[k]["marks"])
        by[i, arm, rep] = (a["planned"] + b["planned"], rec)
    full = {}
    for arm in x.ORDER:
        passes = []
        for rep in (1, 2):
            cards = [by[i, arm, rep] for i in range(1, 8)]
            total = Counter()
            splits = {kind: Counter() for kind, _ in cards}
            for kind, values in cards:
                total.update(values)
                splits[kind].update(values)
            passes.append(
                {
                    "total": dict(total),
                    "paths": {kind: dict(v) for kind, v in splits.items()},
                }
            )
        repeated = {
            tag: [
                i for i in range(1, 8) if all(by[i, arm, r][1].get(tag) for r in (1, 2))
            ]
            for tag in ("later_limit", "later_index", "claim", "position_only")
        }
        full[arm] = {"passes": passes, "repeated": repeated}
    return {"cost": usage, "conditions": full}


def check():
    data = h.get(x.DOC)
    need(h.digest(data) == DIGEST)
    return summarize(data)


if __name__ == "__main__":
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--runs", type=Path)
    parsed = arg.parse_args()
    if parsed.runs:
        need(x.execute(parsed.runs.resolve()) == h.get(x.DOC))
    print(h.encode(check()))
