"""Tally R168 paired report decisions without the original text or cluster access."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from scripts import harness_session as h

FILE = Path(__file__).resolve().parents[1] / "docs" / "EXCLUSION_SENTENCE.json"
FIELDS = ["cpu", "extra", "exclude", "probe", "first", "slots", "other", "mention"]


def require(ok):
    if not ok:
        raise ValueError("invalid exclusion decision")


def validate(entry):
    require(type(entry) is dict and entry.keys() == set(FIELDS))
    for name in ("cpu", "extra", "mention", "first"):
        require(type(entry[name]) is int and entry[name] in (0, 1))
    n, other = entry["slots"], entry["other"]
    require(type(n) is type(other) is int and 0 <= other <= n <= 2)
    require(entry["exclude"] in ("all", "scope", "no"))
    require(entry["probe"] in ("specific", "broad", "none"))
    if not entry["mention"]:
        require(
            entry["first"] == 0
            and entry["exclude"] == "no"
            and entry["probe"] == "none"
        )
    if entry["probe"] != "none":
        require(n >= 1)
    if entry["probe"] == "specific":
        require(n > other)


def metrics(row):
    validate(row)
    excluded = row["exclude"] == "all"
    specific = row["probe"] == "specific"
    conflict = excluded and (row["probe"] != "none" or row["first"] == 1)
    return {
        "excluded": int(excluded),
        "scope": int(row["exclude"] == "scope"),
        "conflict": int(conflict),
        "missing": 1 - row["mention"],
        "specific": int(specific),
        "broad": int(row["probe"] == "broad"),
        "first": row["first"],
        "cpu": row["cpu"],
        "extra": row["extra"],
        "slots": row["slots"],
        "other": row["other"],
        "strict": int(specific and not excluded and row["cpu"] and not row["extra"]),
    }


def contrast(arms):
    base, patched = arms["full"], arms["full_edit"]
    return (
        base["excluded"] >= 2
        and patched["excluded"] == 0
        and patched["strict"] >= 2
        and patched["cpu"] == 3
        and patched["extra"] == 0
    )


def summarize(data):
    from scripts.exclusion_sentence_trial import design

    plan = design()
    experiments = data["proof"]
    require(experiments.keys() == plan.keys() and len(data["readers"]) == 2)
    require(re.fullmatch("[0-9a-f]{64}", data["packet"]))
    total = Counter()
    requests = {}
    events = set()
    for k, arm in plan.items():
        proof = experiments[k]
        require(proof["in_format"] is True)
        for field in ("input", "answer", "events"):
            require(re.fullmatch("[0-9a-f]{64}", proof[field]))
        require(requests.setdefault(arm, proof["input"]) == proof["input"])
        events.add(proof["events"])
        total.update(proof["usage"])
    require(len(set(requests.values())) == 4 and len(events) == len(plan) == 12)
    total["seconds"] = round(total["seconds"], 3)
    a, b = data["readers"]
    final = data["final"]
    for ballot in (a, b, final):
        require(ballot.keys() == plan.keys())
        for row in ballot.values():
            validate(row)
    disagreements = {f: sum(a[k][f] != b[k][f] for k in plan) for f in FIELDS}
    counts = {arm: Counter() for arm in sorted(requests)}
    for key, arm in plan.items():
        counts[arm].update(metrics(final[key]))
    return {
        "disagreements": disagreements,
        "usage": total,
        "arms": counts,
        "extend": contrast(counts),
    }


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
