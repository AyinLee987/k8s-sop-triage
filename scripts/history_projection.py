"""R193. V4 conditional projection. No rewriting or judging of new answers."""

import csv
from collections import Counter

from scripts import history_first_score as review

h, require = review.h, review.require
ZERO = {("02", 3), ("12", 2), ("15", 3), ("17", 2), ("17", 3), ("22", 3)}


def match_rule(papers):
    """Recheck the old literal filter on the archived 'explains' fields."""
    from scripts.secondary_audit import rule

    return {
        (s, i)
        for s, p in papers.items()
        for i, r in enumerate(p["list"], 1)
        if r["role"] == "secondary" and rule(r["explains"])
    }


def choices(rows, positions):
    """Never use the reviewer's free-text label or the retrospective event code to choose."""
    plan = review.task.design()
    require(rows.keys() == plan.keys())
    pairs = {arm: [set(), set()] for arm in ("list", "both")}
    for k, (slot, arm, r) in plan.items():
        if arm not in pairs or rows[k]["issue"]:
            continue
        for section, i, span, _ in rows[k]["alerts"]:
            if section == "list" and span is not None and (slot, i) in positions:
                pairs[arm][r - 1].add((slot, i))
    require(ZERO <= positions)
    out = {"base": set(), "literal": ZERO.copy(), "all": set(positions)}
    for arm, (a, b) in pairs.items():
        out.update({arm + "1": a, arm + "2": b, arm + "_twice": a & b})
    return out


def load(folder):
    ref = h.get(folder / "HISTORY_SCREEN.json")
    slots = {(v["case"], v["author"]): s for s, v in ref.items()}

    def table(name):
        with (folder / name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    labels = {}
    for r in table("HANDOFF_ROUTES.csv"):
        key = (slots[r["case"], r["author"]], int(r["item"]))
        item = (r["extra"], r["reference"])
        require(item in {("0", "keep"), ("1", "history"), ("1", "wait"), ("?", "wait")})
        require(labels.setdefault(key, item) == item)
    require(len(labels) == 19)
    grades = {}
    for r in table("CODEX_LIVE_V4_FULL.csv"):
        name = (r["case"], review.task.screen.old.AUTHORS[r["model"]])
        if name not in slots:
            continue
        slot = slots[name]
        exact = r["causes"] == r["locations"] == r["correct_mechanisms"]
        extra = int(r["extra"])
        success = bool(int(r["passed"]))
        require(r["strict"] == r["passed"] and success == (exact and extra == 0))
        require(slot not in grades)
        grades[slot] = [*name, exact, extra, success]
    require(grades.keys() == ref.keys() and len(grades) == 36)
    return labels, grades


def project(grades, labels, moved):
    require(moved <= labels.keys())
    totals = Counter()
    before, after = Counter(), Counter()
    gain, loss, blocked = [], [], {}
    for s, (case, author, exact, extra, passed) in sorted(grades.items()):
        marks = Counter(labels[key][0] for key in moved if key[0] == s)
        totals.update(marks)
        require(marks["1"] <= extra)
        problems = []
        if not exact:
            problems.append("diagnosis")
        if marks["1"] < extra:
            problems.append("remaining")
        if marks["0"]:
            problems.append("truth")
        if marks["?"]:
            problems.append("unknown")
        ok = not problems
        require(marks or ok == passed)
        before[author] += int(passed)
        after[author] += int(ok)
        if passed != ok:
            (gain if ok else loss).append(s)
        elif marks and not ok:
            blocked[s] = problems
    return {
        "before": dict(before),
        "after": dict(after),
        "gain": gain,
        "loss": loss,
        "blocked": blocked,
        "scenes": sorted({grades[s][0] for s in gain}),
        "extra": totals["1"],
        "truth": totals["0"],
        "unknown": totals["?"],
        "wait": sum(labels[x][1] == "wait" for x in moved),
        "moved": [list(x) for x in sorted(moved)],
    }


def read(folder=review.ROOT):
    data = h.get(folder / "HISTORY_FIRST.json")
    review.summarize(data, folder)
    labels, grades = load(folder)
    return {
        k: project(grades, labels, action)
        for k, action in choices(data, set(labels)).items()
    }


if __name__ == "__main__":
    print(h.encode(read()))
