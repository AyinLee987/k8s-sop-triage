"""R246. Read paired outcomes in a fixed order. No inference about service causality."""

from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

from scripts import symptom_joint as j

h, need, prior = j.h, j.need, j.g.prior
DOC = prior.ROOT / "SYMPTOM_JOINT.json"
DIGEST = "f03850ed45a0be3bf663ff9902cfd9d6bfb3da038faa2cebbb57c427bd402355"


def read(rows):
    jobs = j.design()
    need(rows.keys() == jobs.keys())
    prior.cost(rows)
    marks = j.prev.readings()
    ids = j.g.archive()[0]
    for k, (s, m, r) in jobs.items():
        key = s, tuple(m), r
        need(key not in marks)
        marks[key] = prior.judge(ids.get(s, s[:4]), rows[k]["marks"])
    need(len(marks) == 274)
    return ids, marks


def classify(bits):
    need(len(bits) in (2, 4) and set(bits) <= set("01?"))
    if "?" in bits:
        return "missing"
    if "1" not in bits:
        return "never"
    if bits[0] == "1":
        return "original_pass"
    if bits == "0001":
        return "joint_only"
    if len(bits) == 4 and bits[-1] == "0":
        return "joint_regression"
    return "single_sufficient"


def outcome(grades):
    bits = {}
    for metric in ("success", "strict"):
        seq = "".join("?" if v is None else str(int(v[metric])) for v in grades)
        bits[metric] = {
            "bits": seq,
            "type": classify(seq),
            "joint_breaks_single": len(seq) == 4
            and "?" not in seq
            and "1" in seq[1:3]
            and seq[3] == "0",
        }
    return {
        **bits,
        "extra": [v["extra"] if v else None for v in grades],
        "pairs": [v["causes"] if v else None for v in grades],
    }


def stability(reads, metric):
    a, b = [row[metric] for row in reads]
    if "missing" in (a["type"], b["type"]):
        return "missing"
    return a["type"] if a["bits"] == b["bits"] else "disagree"


def impact(before, after, idx):
    if before is None or after is None:
        return "missing"
    p0, m0 = before["causes"][idx]
    p1, m1 = after["causes"][idx]
    return {
        "same_grade": before == after,
        "pass_change": int(after["success"]) - int(before["success"]),
        "strict_change": int(after["strict"]) - int(before["strict"]),
        "extra_change": after["extra"] - before["extra"],
        "target_same": (p0, m0) == (p1, m1),
        "original_matched": p0 == m0 == "对",
        "now_matched": p1 == m1 == "对",
    }


def true_causes(ids, marks, *, other_removed=False):
    _, _, _, labels = j.prev.score.previous.archive()
    confirmed = {(s, i) for (s, i), remove in labels.items() if not remove}
    targets = {("H" + s, 2): v for s, v in j.g.r.form.CPU.items()}
    targets.update(j.hg.symptom.historical.MATCH)
    need(confirmed == targets.keys())
    summary = {}
    versions = j.all_versions()
    for (s, i), target in sorted(targets.items()):
        before, after = (), (i,)
        if other_removed:
            if len(versions[s]) != 4:
                continue
            after = versions[s][-1]
            before = tuple(k for k in after if k != i)
        refs = prior.grader._truth(ids.get(s, s[:4]))
        (idx,) = [k for k, row in enumerate(refs) if row["object"]["name"] == target]
        summary[s] = [
            impact(marks[s, before, rep], marks[s, after, rep], idx) for rep in (1, 2)
        ]
    return summary


def losses(reads, metric):
    def both(vs, test):
        return all(test(v[metric]) for v in vs)

    return {
        "joint_breaks_single": sorted(
            s for s, vs in reads.items() if both(vs, lambda v: v["joint_breaks_single"])
        ),
        "single_breaks_original": sorted(
            (s, i + 2)
            for s, vs in reads.items()
            for i in range(1 if len(vs[0]["extra"]) == 2 else 2)
            if both(
                vs, lambda v, idx=i: v["bits"][0] == "1" and v["bits"][1 + idx] == "0"
            )
        ),
    }


def summarize(rows):
    ids, marks = read(rows)
    versions = j.all_versions()
    groups, _ = j.prev.choices()
    details = {}
    totals = {}
    for p, group in groups.items():
        subset = sorted(s for s in group if len(versions[s]) > 1)
        for s in subset:
            details[s] = [
                outcome([marks[s, m, rep] for m in versions[s]]) for rep in (1, 2)
            ]
        totals[p] = {
            metric: dict(Counter(stability(details[s], metric) for s in subset))
            for metric in ("success", "strict")
        }
    return {
        "cost": prior.cost(rows),
        "totals": totals,
        "reads": details,
        "real": true_causes(ids, marks),
        "conditional": true_causes(ids, marks, other_removed=True),
        "losses": {metric: losses(details, metric) for metric in ("success", "strict")},
    }


def check():
    rows = h.get(DOC)
    need(h.digest(rows) == DIGEST)
    return summarize(rows)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(j.execute(args.root.resolve()) == h.get(DOC))
    print(h.encode(check()))
