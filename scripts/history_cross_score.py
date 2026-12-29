"""R203. Score paired regrades. Keep original HolmesGPT grading separate."""

import argparse
from pathlib import Path

from scripts import history_cross as task
from scripts import history_revision_audit as audit
from scripts import history_revision_score as prior

ROOT, h, require = task.ROOT, task.h, task.require
LOCK = "2572869f371fc1c6feb681c3f05fa4d6b721940499660a26684acc066254aca0"
# Manual comparison of all 18 secondaries with the relevant V4 target and
# substantive mechanism. These annotations are not inputs to any action or grade.
MATCH = {
    ("FL04-r2", 3): "frontend",
    ("FL08-r3", 2): "cartservice",
    ("FV02-r1", 2): "frontend",
    ("FV02-r2", 2): "frontend",
    ("FV02-r3", 3): "frontend",
    ("FV07-r1", 2): "emailservice",
    ("FV07-r2", 2): "currencyservice",
    ("FV07-r3", 2): "currencyservice",
}


def legacy():
    book = {}
    for group in ("v4-learn", "v4-pilot"):
        rows = h.get(ROOT.parent / "results" / "grading" / group / "grades_final.json")[
            "runs"
        ]
        for r in rows:
            batch, case, rep = r["id"].split()
            s = case + "-" + rep
            require(
                case in task.old.BATCHES[batch]
                and s not in book
                and (group == "v4-learn") == case.startswith(task.FORMAL)
            )
            require(type(r["pass"]) is bool and type(r["strict_pass"]) is bool)
            book[s] = {
                "success": r["pass"],
                "strict": r["strict_pass"],
                "extra": r["extra_count"],
            }
    require(set(book) == set(task.task.roster()))
    return book


def matches():
    ref = task.old.reference()
    require(MATCH.keys() <= ref.keys())
    for (s, _), target in MATCH.items():
        require(target in {z["object"]["name"] for z in task.live.grade._truth(s[:4])})
    return set(MATCH)


def changes(actions, group):
    truth = matches()
    items = {k for k in task.old.reference() if k[0] in group}
    info = {}
    for a in task.ARMS:
        moved = {(s, i) for s in group for i in actions[s][a]}
        require(moved <= items)
        info[a] = {
            "papers": len({s for s, _ in moved}),
            "items": len(moved),
            "targets": len(items & truth),
            "moved_targets": [[s, i] for s, i in sorted(moved & truth)],
            "moved_other": len(moved - truth),
        }
    return info


def compare(read, group, original, actions, rep):
    scores = {
        a: {s: read[s, tuple(actions[s][a]), rep] for s in group} for a in task.ARMS
    }
    base = scores["O"]
    return {
        "legacy": {
            m: prior.compare({s: original[s] for s in group}, base, m)
            for m in ("success", "strict")
        },
        "arms": {
            a: {m: prior.compare(base, sc, m) for m in ("success", "strict")}
            for a, sc in scores.items()
        },
    }


def summarize(rows):
    actions = task.routes()
    jobs = task.plan(actions)
    require(
        h.digest([actions, jobs])
        == "7d6af29c0a4322e6019cfd225ae2c1ff97c257799a67801f4cbf7a47777c2871"
    )
    original = legacy()
    require(rows.keys() == jobs.keys())
    cost = prior.cost(rows)
    read = {
        (s, tuple(move), rep): prior.judge(s[:4], rows[k]["marks"])
        for k, (s, move, rep) in jobs.items()
    }
    require(len(read) == len(jobs))
    summary = {"cost": cost}
    for split in ("formal", "pilot"):
        group = sorted(
            s for s in actions if s.startswith(task.FORMAL) == (split == "formal")
        )
        rounds = [compare(read, group, original, actions, r) for r in (1, 2)]
        stable = {}
        for a in task.ARMS:
            first, second = [r["arms"][a]["success"] for r in rounds]
            gain = set(first["gain"]) & set(second["gain"])
            stable[a] = {
                "gain": sorted(gain),
                "sites": sorted({s[:4] for s in gain}),
                "loss_either": sorted(set(first["loss"]) | set(second["loss"])),
                "missing_either": sorted(
                    set(first["missing"]) | set(second["missing"])
                ),
            }
        summary[split] = {
            "moves": changes(actions, group),
            "reads": rounds,
            "stable": stable,
        }
    return summary


def recover(root):
    stage = task.prepare(root / "transfer196")
    return audit.check(
        root / "grades203",
        stage.model,
        stage.schema,
        stage.jobs,
        stage.prompts,
        LOCK,
        lambda s, result: task.live.grade.inspect(s[:4], result),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs", type=Path)
    args = p.parse_args()
    data = h.get(ROOT / "HOLMES_REVISIONS.json")
    if args.runs:
        require(recover(args.runs.resolve()) == data)
    print(h.encode(summarize(data)))
