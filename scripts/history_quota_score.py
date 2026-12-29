"""R205. Count cited secondary warnings independently of programmatic holds."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_cross_score as label
from scripts import history_quota_trial as task
from scripts import history_revision_audit as audit

ROOT, h, require = task.ROOT, task.h, task.require
LOCK = "b69c91d44cde62d44c2c6f7f1b47b6144ca12a74b1bc32d361e25ac19ef9defc"
LEDGER = "e15cdae0f83ac42aef806fb810ebc55fc1a5ea4670ea5b5f318ea32199ebdf7b"


def design():
    evidence = h.get(ROOT / "HOLMES_QUOTA.json")
    jobs = task.plan(evidence)
    require(h.digest([evidence, jobs]) == LEDGER)
    return evidence, jobs


def decode(rows):
    evidence, jobs = design()
    require(jobs.keys() == rows.keys())
    costs = label.prior.cost(rows)
    readings = {}
    for k, (s, a, r) in jobs.items():
        readings[s, a, r] = rows[k]["marks"]
    slots = {k.split(".")[0] for k in evidence}
    old = h.get(ROOT / "HOLMES_TRANSFER.json")
    for k, (s, _, r) in task.x.task.design().items():
        if s not in slots:
            continue
        require(not old[k]["issue"])
        readings[s, "old", r] = [v[:3] for v in old[k]["alerts"]]
        if (s, "V", r) not in readings:
            require(task.appendix(evidence, s, "M") == task.appendix(evidence, s, "V"))
            readings[s, "V", r] = readings[s, "M", r]
    require(len(readings) == 6 * len(slots))
    return costs, readings


def ids(items):
    return [f"{s}.{i}" for s, i in sorted(items)]


def count(readings, slots, a, r, eligible):
    warnings = Counter()
    flagged = set()
    missing = []
    for s in slots:
        marks = readings[s, a, r]
        if marks is None:
            missing.append(s)
            continue
        require(type(marks) is list)
        if not marks:
            warnings["no_alert"] += 1
        for part, i, loc in marks:
            require(part in ("list", "body") and type(i) is int)
            warnings[part] += 1
            if loc is None:
                warnings["invalid"] += 1
                continue
            require(
                type(loc) is list
                and len(loc) == (3 if part == "list" else 2)
                and all(type(t) is int and t >= 0 for t in loc)
                and 8 <= loc[-1] - loc[-2] <= 220
                and (i > 0 if part == "list" else i == 0)
            )
            if part == "list":
                if (s, i) in eligible:
                    flagged.add((s, i))
                else:
                    warnings["primary"] += 1
    return flagged, dict(warnings), sorted(missing)


def groups():
    info = task.x.old.reference()
    truth = label.matches()
    past = {k for k, v in info.items() if v[1] == "early"}
    require(len(truth) == 8 and len(past) == 4 and not truth & past)
    evidence, _ = design()
    hold = set()
    for key in info:
        d = evidence[ids([key])[0]]["version"]
        if d and d["container"] == "server" and d["new_m"] < d["old_m"]:
            hold.add(key)
    return set(info), truth, past, hold


def summary(rows):
    costs, readings = decode(rows)
    eligible, truth, past, hold = groups()
    out = {"cost": costs}
    for split in ("formal", "pilot"):
        subset = {
            k for k in eligible if k[0].startswith(task.x.FORMAL) == (split == "formal")
        }
        slots = sorted({s for s, _ in subset})
        out[split] = {
            "n": len(slots),
            "items": len(subset),
            "targets": len(truth & subset),
            "early": len(past & subset),
        }
        for a in ("old", "M", "V"):
            runs = []
            for r in (1, 2):
                flagged, warnings, missing = count(readings, slots, a, r, subset)
                released = flagged - hold
                runs.append(
                    {
                        "missing": missing,
                        "warnings": warnings,
                        "all": ids(flagged),
                        "true": ids(flagged & truth),
                        "early": ids(flagged & past),
                        "other": ids(flagged - truth),
                        "held": ids(flagged & hold),
                        "with_hold": {
                            "true": ids(released & truth),
                            "early": ids(released & past),
                            "other": ids(released - truth),
                        },
                        "wrong_hold": ids((flagged & hold) - truth),
                    }
                )
            out[split][a] = runs
    return out


def recover(root):
    stage = task.prepare(root / "transfer196")
    papers = task.x.task.archive()
    return audit.check(
        root / "trial205",
        stage.model,
        stage.schema,
        stage.jobs,
        stage.prompts,
        LOCK,
        lambda s, result: task.x.task.inspect(papers[s], "open", result),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs", type=Path)
    args = p.parse_args()
    data = h.get(ROOT / "HOLMES_QUOTA_REVIEW.json")
    if args.runs:
        require(recover(args.runs.resolve()) == data)
    print(h.encode(summary(data)))
