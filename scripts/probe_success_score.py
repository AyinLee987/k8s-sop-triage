"""R314. Count two concordant votes per report on one fixed dual-fault ticket."""

from __future__ import annotations

from collections import Counter
from random import Random

from scripts import probe_success as p

h, need, paired = p.h, p.need, p.prior.paired
DOC = p.DOC.with_name("PROBE_SUCCESS.json")
DIGEST = "3fd0019c9725ca98ea62483e32198370174316aef4b4ac5a36b350ef06948ffd"
REVIEW = "e709258f1ae5eefa1311c124b7dc8d5172b693d51c6ae23b4d6ff3ce7722ebbc"
GRADING = "e198275fbdfc39cc2f5a8c6eefba5fc8fdb93cbc3113b11ccad3394a57a3add4"
ORIGINAL = ("original", 1)


def validate(row):
    mark = row["marks"]
    need(bool(row["issue"]) == (mark is None))
    usage = row["usage"]
    if usage is not None:
        need(len(usage) == 3 and all(type(n) is int and n >= 0 for n in usage))
        need(usage[2] <= usage[0])
    return mark


def read(data):
    meta = p.fixed()
    truth = p.q.grade._truth(p.CASE)
    need(
        [(t["object"]["name"], t["mechanism"], t["decidable"]) for t in truth]
        == [("cartservice", "cpu", True), ("recommendationservice", "network", True)]
    )
    tasks = meta["schedule"]
    need(data["reviews"].keys() == tasks.keys())
    expected = {(a, r) for a in p.ARMS for r in range(1, p.ROUNDS + 1)}
    need(set(map(tuple, tasks.values())) == expected and len(tasks) == len(expected))
    focus = meta["recovered"]["index"]
    count = len(p.prior.load_inputs()["observations"][p.CASE]["probe"]["rows"])
    ids = {f"E{i:02}" for i in range(1, count + 1)}
    available = [ORIGINAL]
    marks = {}
    for j, (arm, r) in tasks.items():
        mark = validate(data["reviews"][j])
        marks[arm, r] = mark
        if mark is None:
            continue
        refs = mark["refs"]
        need(refs is None or (set(refs) <= ids and len(refs) == len(set(refs))))
        available.append((arm, r))

    order = Random(meta["grade_seed"])
    roster = sorted(available)
    jobs = p.q.t.numbered(
        [[*job, i] for i in (1, 2) for job in order.sample(roster, len(roster))]
    )
    need(data["jobs"] == jobs and data["grades"].keys() == jobs.keys())
    pairs = {key: [None, None] for key in [ORIGINAL, *sorted(expected)]}
    for j, (arm, r, i) in jobs.items():
        pairs[arm, r][i - 1] = validate(data["grades"][j])
    return pairs, marks, f"E{focus:02}"


def same(values):
    if None in values:
        return "missing"
    return values[0] if values[0] == values[1] else "split"


def histogram(values):
    return dict(sorted(Counter(values).items()))


def summarize(pairs):
    results = [paired.paired_verdicts(p.CASE, [votes], copies=1) for votes in pairs]
    causes = []
    for i in range(2):
        axes = {}
        for index, field in enumerate(("position", "mechanism")):
            axes[field] = histogram(
                same([v["causes"][i][index] if v else None for v in votes])
                for votes in pairs
            )
        causes.append(
            {
                **axes,
                "credited": sum(r["causes"][i]["credit"] == "yes" for r in results),
            }
        )
    return {
        "reports": len(pairs),
        "success": histogram(x["success"] for x in results),
        "strict": histogram(x["strict"] for x in results),
        "vote_disagreement": sum(x["judge_disagreements"] for x in results),
        "label_disagreement": sum(
            a is not None and b is not None and a != b for a, b in pairs
        ),
        "any_extra": sum(
            any(v is not None and v["extra"] > 0 for v in vs) for vs in pairs
        ),
        "causes": causes,
    }


def citations(marks, focus):
    valid = [v for v in marks if v is not None]
    return {
        "received": len(valid),
        "complete": sum(v["status"] == "complete" for v in valid),
        "located": sum(v["located"] is True for v in valid),
        "basis": sum(v["basis"] for v in valid),
        "invalid_refs": sum(v["refs"] is None for v in valid),
        "focus_cited": sum(focus in (v["refs"] or []) for v in valid),
    }


def decision(groups):
    """Perturb pass counts only. Hold completeness, extra labels and cart safety fixed."""
    yes = {arm: groups[arm]["success"].get("yes", 0) for arm in p.ARMS}
    safe = all(
        groups[a]["citations"]["complete"] == p.ROUNDS
        and groups[a]["causes"][0]["credited"] == p.ROUNDS
        and groups[a]["any_extra"] == 0
        for a in ("D", "F")
    )

    def advance(counts):
        return (
            safe
            and counts["D"] >= 5
            and counts["D"] - counts["C"] >= 2
            and counts["F"] > counts["E"]
        )

    move = advance(yes)
    flips = []
    for a in p.ARMS:
        for delta in (-1, 1):
            n = yes[a] + delta
            if 0 <= n <= p.ROUNDS and advance({**yes, a: n}) != move:
                flips.append([a, delta])
    best_controls = dict(yes)
    for a in ("C", "E"):
        best_controls[a] += sum(
            groups[a]["success"].get(k, 0) for k in ("missing", "split")
        )
    return {
        "passes": yes,
        "D-C": yes["D"] - yes["C"],
        "F-E": yes["F"] - yes["E"],
        "E-C": yes["E"] - yes["C"],
        "safe": safe,
        "advance": move,
        "one_count_changes_decision": flips,
        "advance_with_unclear_controls_passing": advance(best_controls),
    }


def score(data):
    pairs, marks, focus = read(data)
    arms = {}
    for a in p.ARMS:
        keys = [(a, r) for r in range(1, p.ROUNDS + 1)]
        arms[a] = {
            **summarize([pairs[k] for k in keys]),
            "citations": citations([marks[k] for k in keys], focus),
        }
    return {
        "original": summarize([pairs[ORIGINAL]]),
        "arms": arms,
        "decision": decision(arms),
        "cost": {name: paired.costs(data[name]) for name in ("reviews", "grades")},
    }


def frozen(data):
    need(h.digest(data["reviews"]) == REVIEW and data["grade_digest"] == GRADING)
    return score(data)


def recover(root):
    data = p.execute(root)
    return {"input": p.INPUT, "data": data, "results": frozen(data)}


def verified():
    record = h.get(DOC)
    need(h.digest(record) == DIGEST and record["input"] == p.INPUT)
    need(frozen(record["data"]) == record["results"])
    return record["results"]


if __name__ == "__main__":
    print(verified()["decision"])
