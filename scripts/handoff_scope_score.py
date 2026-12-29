"""R253. Score scope placement and first observable item separately.

Each result describes one table and one independent reading. Repeated tables
are not independent incidents. Positions follow the original one-based order.
"""

from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path

from scripts import handoff_scope as trial

h, need = trial.h, trial.need
cost = trial.live.grade.prior.cost
DOC = trial.live.grade.prior.ROOT / "HANDOFF_SCOPE.json"
DIGEST = "4cae4ec0221eb88295606b71b0b2e603eed3d07f7ec41d670b33c3d6d4ba4675"
LABELS = "4265161aa23d03e1b929cdd8c78f8228c57d96df6e4072ee329a62d98537377f"
ARMS = ("unchanged", "all", *trial.ARMS)
PAIRS = (("R", "F"), ("S", "SF"), ("R", "S"), ("F", "SF"))


def labels():
    slots = trial.slots()
    original, groups, _, truth = trial.old.archive()
    need(h.digest([[s, i, t] for (s, i), t in sorted(truth.items())]) == LABELS)
    parts = {
        "old": {s for s, ix in original.items() if ix},
        "new": set(slots) - original.keys(),
    }
    need(len(parts["old"]) == 33 and len(parts["new"]) == 4)
    for k, v in groups.items():
        parts[k] = parts["old"] & v
    flags = trial.live_score.check()["table"]
    for k, (case, arm) in trial.draft.identities().items():
        key = "D" + k
        gate = flags[case][arm]["draft_evidence"]["earliest_placement"]
        if case == "FV01":
            need(
                slots[key] == [2]
                and gate
                == {
                    "status": "candidate",
                    "topics": ["catalog"],
                    "region": "draft",
                    "number": 2,
                }
            )
            truth[key, 2] = True
        else:
            need(not slots[key] and gate["status"] == "absent")
    return {s: {i: truth.get((s, i)) for i in ix} for s, ix in slots.items()}, parts


def decode(ix, mark):
    if mark is None:
        return None
    need(
        type(mark) is dict
        and mark.keys() == {"first", "quotes"}
        and type(mark["first"]) is int
    )
    need(type(mark["quotes"]) is list)
    out = []
    for v in mark["quotes"]:
        need(type(v) is list and len(v) == 4)
        i, f, start, length = v
        need(type(i) is int and i in ix and f in ("cause", "explains"))
        need(type(start) is int and type(length) is int and start >= 0 and length >= 2)
        out.append(i)
    need(out == sorted(set(out)) and mark["first"] == (out[0] if out else 0))
    return out


def decision(truth, move):
    """Never credit a later target when an earlier ordinal lacks a reference label."""
    valid = move is not None
    action = set(move or ())
    need(action <= truth.keys())
    bad = {i for i, t in truth.items() if t is True}
    good = {i for i, t in truth.items() if t is False}
    unknown = truth.keys() - good - bad
    expected = min(bad, default=0)
    earlier = any(not expected or i < expected for i in unknown)
    first = None if earlier else expected
    selected = min(action, default=0) if valid else None
    eligible = bool(bad or good or not truth)
    return {
        "action": move,
        "valid": valid,
        "target": first,
        "first": None if first is None else first == selected,
        "known": (valid and action - unknown == bad) if eligible else None,
        "full": (valid and action == bad) if not unknown else None,
        "moved": len(action & bad),
        "lost": len(action & good),
        "pending": len(action & unknown),
        "unread": 0 if valid else len(truth),
    }


def count(group, results):
    rows = [results[s] for s in sorted(group)]

    def fraction(k, pool):
        return [sum(r[k] is True for r in pool), sum(r[k] is not None for r in pool)]

    return {
        "n": len(rows),
        "invalid": sum(not r["valid"] for r in rows),
        **{k: sum(r[k] for r in rows) for k in ("moved", "lost", "pending", "unread")},
        "first": fraction("first", [r for r in rows if r["target"]]),
        "no_error": fraction("first", [r for r in rows if r["target"] == 0]),
        "known": fraction("known", rows),
        "full": fraction("full", rows),
    }


def compare(group, base, after, metric):
    """List individual changes. Do not silently drop a failed response."""
    out = {"gain": [], "regression": [], "invalid": [], "same": 0}
    for s in sorted(group):
        b, a = base[s], after[s]
        if metric == "first" and not b["target"]:
            continue
        if b[metric] is None:
            continue
        if not (b["valid"] and a["valid"]):
            out["invalid"].append(s)
        elif b[metric] == a[metric]:
            out["same"] += 1
        else:
            out["gain" if a[metric] else "regression"].append(s)
    return out


def score(rows):
    truth, groups = labels()
    jobs = trial.design()
    return evaluate(rows, jobs, truth, groups, ARMS, PAIRS, ("old", "new"))


def evaluate(rows, jobs, truth, groups, arms, contrasts, paired_groups):
    """Use exactly the same outcome definitions for subsequent crossed trials."""
    need(
        {tuple(v) for v in jobs.values()}
        == {
            (s, a, rep)
            for s in truth
            for a in arms
            if a not in ("unchanged", "all")
            for rep in (1, 2)
        }
    )
    need(len(jobs) == len({tuple(v) for v in jobs.values()}))
    need(rows.keys() == jobs.keys())
    usage = cost(rows)
    choices = {
        (s, a, rep): decode(truth[s], rows[k]["marks"])
        for k, (s, a, rep) in jobs.items()
    }
    analyses = []
    for rep in (1, 2):
        by_arm = {}
        for arm in arms:
            by_arm[arm] = {}
            for s, t in truth.items():
                move = {"unchanged": [], "all": list(t)}.get(
                    arm, choices.get((s, arm, rep))
                )
                by_arm[arm][s] = decision(t, move)
        totals = {
            g: {a: count(members, results) for a, results in by_arm.items()}
            for g, members in groups.items()
        }
        pairs = {
            g: {
                a + "-" + b: {
                    key: compare(groups[g], by_arm[a], by_arm[b], key)
                    for key in ("first", "known", "full")
                }
                for a, b in contrasts
            }
            for g in paired_groups
        }
        analyses.append({"results": by_arm, "totals": totals, "paired": pairs})
    return {"cost": usage, "reads": analyses}


def check():
    rows = h.get(DOC)
    need(h.digest(rows) == DIGEST)
    return score(rows)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.root:
        need(trial.execute(args.root.resolve()) == h.get(DOC))
    data = check()
    print(h.encode(data["cost"]))
    for reading in data["reads"]:
        print(h.encode({g: reading["totals"][g] for g in ("old", "new")}))
