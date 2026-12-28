"""Rebuild paired handoff counts from the public, label-free session outputs."""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

from scripts import cart_handoff as task

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "CART_TRACE_HANDOFF.csv"
STEPS = ("first", "second", "review")
FLAGS = ("opposite", "guess_right", "guess_wrong")


def read():
    with LEDGER.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def check(r, job):
    locked = task.grade(job, None)
    if any(r[k] != locked[k] for k in ("request", "mode", "view1", "view2", "truth")):
        raise ValueError("receipt reference mismatch")
    if r["first"] == "invalid":
        if any(r[k] != v for k, v in locked.items()):
            raise ValueError("partial session")
        return None
    if not re.fullmatch("[0-9a-f]{64}", r["digest"]):
        raise ValueError("bad digest")
    stage, where = task.localize(
        r["first"], r["second"], (r["view1"], r["view2"]), r["truth"]
    )
    if (stage, where) != (int(r["early"]), r["fields"]):
        raise ValueError("localization mismatch")
    if int(r["stage"]) not in (0, 1, 2) or not re.fullmatch(
        r"-|(?=.)g?a?r?", r["marked"]
    ):
        raise ValueError("bad field selection")
    return [
        task.classify(r[k], r[ref], r["truth"])
        for k, ref in zip(STEPS, ("view1", "view2", "view2"), strict=True)
    ]


def update(c, r, flags):
    c["planned"] += 1
    c["tokens"] += int(r["tokens"] or 0)
    if not flags:
        c["invalid"] += 1
        return
    c["valid"] += 1
    for s, group in zip(STEPS, flags, strict=True):
        c[s + "_exact"] += not any(group.values())
        for kind, keys in group.items():
            c[s + "_" + kind + "_fields"] += len(keys)
        c[s + "_assertion_error"] += any(group[k] for k in FLAGS)
        c[s + "_miss"] += bool(group["miss"])
    if int(r["early"]):
        c["with_error"] += 1
        c["located"] += (
            int(r["stage"]) == int(r["early"]) and r["fields"] == r["marked"]
        )
    else:
        c["false_alarm"] += int(r["stage"]) != 0 or r["marked"] != "-"
    for i, label in enumerate(("reread", "review")):
        left, right = flags[i : i + 2]
        previous = set("".join(left[f] for f in FLAGS))
        new = set("".join(right[f] for f in FLAGS))
        unknown_before, unknown_after = (
            {k for k, v in zip(task.FIELDS, r[s], strict=True) if v == "?"}
            for s in STEPS[i : i + 2]
        )
        c[label + "_corrected"] += len(previous - new - unknown_after)
        c[label + "_to_unknown"] += len(previous & unknown_after)
        c[label + "_new_error"] += len(new - previous)
        c[label + "_lost_supported"] += len(
            (new | unknown_after) - previous - unknown_before
        )
    first, second = r["view1"], r["view2"]
    if first != second:
        c["decidable_gain"] += 1
        c["clean_completion"] += (
            r["first"] == first and r["second"] == r["review"] == second
        )


def summarize(rows):
    expected = {(j["request"], j["mode"]): j for j in task.tasks()}
    seen = set()
    counter = {k: Counter() for k in ("all", "repeat", "complete", "pairs")}
    paired = {}
    for r in rows:
        kind = r["mode"]
        request = r["request"]
        job = expected.pop((request, kind), None)
        if not job:
            raise ValueError("unexpected or repeated case")
        flags = check(r, job)
        if flags is not None:
            if r["digest"] in seen:
                raise ValueError("duplicated session")
            seen.add(r["digest"])
        for name in ("all", kind):
            update(counter[name], r, flags)
        paired.setdefault(request, {})[kind] = (r, flags)
    if expected:
        raise ValueError("missing case")
    c = counter["pairs"]
    for pair in paired.values():
        repeated, full = pair["repeat"], pair["complete"]
        if any(p[1] is None for p in pair.values()):
            c["invalid"] += 1
            continue
        c["first_equal"] += repeated[0]["first"] == full[0]["first"]
        for i, step in enumerate(STEPS):
            a, b = [not any(p[1][i].values()) for p in (repeated, full)]
            c[
                step
                + "_"
                + (
                    "both"
                    if a and b
                    else "repeat_only"
                    if a
                    else "complete_only"
                    if b
                    else "neither"
                )
            ] += 1
            da, db = [
                p[0][step] == p[0]["truth"] and not any(p[1][i].values())
                for p in (repeated, full)
            ]
            c[step + "_resolved_delta"] += int(db) - int(da)
    return counter


if __name__ == "__main__":
    print(json.dumps(summarize(read()), indent=2, sort_keys=True))
