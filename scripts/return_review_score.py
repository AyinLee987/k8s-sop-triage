"""R269. Enumerate changes to B1 only, in both directions, under both archived grades."""

from __future__ import annotations

from collections import Counter
from itertools import combinations

from scripts import return_review as q
from scripts import symptom_joint_score as j

h, need = q.h, q.need
METRICS = ("success", "strict")
DOC = j.DOC.with_name("RETURN_REVIEW.json")
DIGEST = "ff89aaf957f1dc197caef08ab4d32a2e4e249e04d9d156958a2c914aa9faf846"


def flip(items, subset):
    return tuple(sorted(set(items) ^ set(subset)))


def transition(before, after):
    need(before in ("00", "11", "01", "10") and after in ("00", "11", "01", "10"))
    if {before, after} == {"00", "11"}:
        return "regression" if before == "11" else "recovery"
    if before == after:
        return {"00": "failed", "11": "passed"}.get(before, "disputed")
    return "disputed"


def minimal(changes, origin, read):
    """All inclusion-minimal transitions to stable pass, starting at a stable fail."""
    need(read(tuple(origin)) == "00")
    out = []
    for n in range(1, len(changes) + 1):
        for subset in combinations(changes, n):
            if (
                not any(set(k) <= set(subset) for k in out)
                and read(flip(origin, subset)) == "11"
            ):
                out.append(list(subset))
    need(out)
    return out


def event(before, after, read):
    a, b = read(tuple(before)), read(tuple(after))
    what = transition(a, b)
    detail = {"reads": [a, b], "effect": what}
    if what in ("regression", "recovery"):
        changes = sorted(set(before) ^ set(after))
        origin = after if what == "regression" else before
        detail["minimum"] = minimal(changes, origin, read)
    return detail


def context(name, row, marks, labels):
    def detail(metric):
        def read(move):
            return "".join(str(int(marks[name, move, rep][metric])) for rep in (1, 2))

        return event(row["before"], row["after"], read)

    indices = sorted(row["restore"] + row["withdraw"])
    tags = {
        str(i): {False: "keep", True: "move", None: "unlabelled"}[labels.get((name, i))]
        for i in indices
    }
    return {"tags": tags, **{m: detail(m) for m in METRICS}}


def simulate(entries, queue, metric, rule):
    totals = Counter(caught=0, blocked=0, blocked_real_restore=0)
    for k, v in entries.items():
        state = v[metric]
        before, after = state["reads"]
        paused = rule in queue[k]["hold"]
        final = before if paused else after
        totals["review"] += int(paused)
        totals["before_pass"] += int(before == "11")
        totals["final_pass"] += int(final == "11")
        totals["final_disputed"] += int(final not in ("00", "11"))
        if paused:
            totals["caught"] += int(state["effect"] == "regression")
            totals["blocked"] += int(state["effect"] == "recovery")
            real = [i for i in queue[k]["restore"] if v["tags"][str(i)] == "keep"]
            totals["blocked_real_restore"] += bool(real)
    return dict(totals)


def run():
    plan = q.check()
    j.check()
    _, marks = j.read(h.get(j.DOC))
    need(all(v is not None for v in marks.values()))
    _, _, _, labels = q.source.previous.archive()
    _, previous = j.j.prev.choices()
    results = {}
    union = {
        m: {"regression": set(), "recovery": set(), "disputed": set()} for m in METRICS
    }
    for arm, queue in plan.items():
        entries = {}
        for k, row in queue.items():
            need(
                previous[k]["B1"] == row["before"] and previous[k][arm] == row["after"]
            )
            entries[k] = context(k, row, marks, labels)
            for metric in METRICS:
                flag = entries[k][metric]["effect"]
                if row["before"] != row["after"] and flag in union[metric]:
                    union[metric][flag].add(k)
        changed = {k: v for k, v in entries.items() if queue[k]["hold"]}
        results[arm] = {
            "changed": changed,
            "unchanged": len(entries) - len(changed),
            "fallback": [k for k, v in queue.items() if v["fallback"]],
            "counts": {
                m: dict(Counter(x[m]["effect"] for x in changed.values()))
                for m in METRICS
            },
            "rules": {
                m: {r: simulate(entries, queue, m, r) for r in q.RULES} for m in METRICS
            },
        }
    unique = {m: {k: sorted(v) for k, v in u.items()} for m, u in union.items()}
    return {"queue": q.SIGN, "trials": results, "unique": unique}


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and run() == obj)
    return obj
