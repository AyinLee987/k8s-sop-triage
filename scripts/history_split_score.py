"""R206. Distinguish proposed actions, valid citations and complete report-level decisions."""

import argparse
from pathlib import Path

from scripts import history_revision_score as score
from scripts import history_split_claims as t
from scripts import history_transfer as transfer

h, require, ROOT = t.h, t.require, t.ROOT
LOCK = "5a03b1c74aebe1a6d02d537e463085d2e4b6eceeb2f09d3c7a414055c39b11e5"


def positions(marks, i):
    if marks is None:
        return [], "missing"
    require(type(marks) is list and i in (0, 2, 3))
    flagged = set()
    issue = ""
    for part, n, loc in marks:
        require(part in ("body", "list") and type(n) is int)
        if i and (part != "list" or n != i):
            return [], "other"
        if loc is None:
            issue = "uncited"
            continue
        require(
            type(loc) is list
            and len(loc) == (3 if part == "list" else 2)
            and all(type(v) is int and v >= 0 for v in loc)
            and 8 <= loc[-1] - loc[-2] <= 220
            and ((part == "list" and 1 <= n <= 3) or (part == "body" and n == 0))
        )
        if part == "list" and n in (2, 3):
            flagged.add(n)
    return sorted(flagged), issue


def decode(data):
    jobs = t.plan()
    require(
        data.keys() == jobs.keys()
        and h.digest(jobs)
        == "2316dda6b7622220c332d1a89733c7650b89178aa1374ffc12a4c9476039e9ab"
    )
    costs = {
        a: score.cost(
            {k: data[k] for k, (_, (_, i), _) in jobs.items() if bool(i) == (a == "S")}
        )
        for a in ("J", "S")
    }
    calls = {
        (s, a, i, r): positions(data[k]["marks"], i)
        for k, (s, (a, i), r) in jobs.items()
    }
    require(len(calls) == len(jobs))
    return costs, calls


def summarize(data):
    costs, calls = decode(data)
    eligible, true, _, _ = t.prior.groups()
    result = {"cost": costs}
    for style, indices in (("J", (0,)), ("S", (2, 3))):
        for arm in ("M", "V"):
            rounds = []
            for r in (1, 2):
                selected = {}
                wrong = []
                missed = []
                exact = []
                issues = []
                for s in t.SLOTS:
                    require({i for name, i in eligible if name == s} == {2, 3})
                    desired = {i for i in (2, 3) if (s, i) not in true}
                    moves = set()
                    valid = True
                    for i in indices:
                        flags, issue = calls[s, arm, i, r]
                        if issue:
                            issues.append([s, i, issue])
                            valid = False
                        moves.update(flags)
                    selected[s] = sorted(moves)
                    if valid and moves == desired:
                        exact.append(s)
                    wrong.extend([s, i] for i in sorted(moves - desired))
                    if valid:
                        missed.extend([s, i] for i in sorted(desired - moves))
                rounds.append(
                    {
                        "selected": selected,
                        "wrong": wrong,
                        "miss": missed,
                        "exact": exact,
                        "issues": issues,
                    }
                )
            result[style + arm] = rounds
    return result


def recover(root):
    stage = t.prepare(root / "transfer196")
    papers = transfer.archive()
    return t.prior.audit.check(
        root / "split206",
        stage.model,
        stage.schema,
        stage.jobs,
        stage.prompts,
        LOCK,
        lambda s, result: transfer.inspect(papers[s], "open", result),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs", type=Path)
    args = p.parse_args()
    data = h.get(ROOT / "HOLMES_SPLIT_REVIEW.json")
    if args.runs:
        require(recover(args.runs.resolve()) == data)
    print(h.encode(summarize(data)))
