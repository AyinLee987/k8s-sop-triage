"""R192. Separate correct evidence from selecting the same target for another reason."""

from collections import Counter

from scripts import history_first_score as first
from scripts import history_specific as task

h, require = task.h, task.require
REASONS = ("time", "other_reason", "separate", "contradicted", "unclear")
# 'time' means the same phenomenon, a historical exclusion and a stated time objection.
# 'separate' is a supported concern outside the specific exclusion task.


def mapped(slot, item):
    require(type(item) is list and len(item) == 5)
    section, i, point, code, reason = item
    require(reason in REASONS and section in ("body", "list"))
    target = slot in first.TARGET and code == first.TARGET[slot][0]
    require(reason not in ("time", "other_reason") or target)
    if target and reason != "time":
        code = "other"
    return [section, i, point, code]


def review(rows, screen):
    group = {}
    reasons = Counter()
    costs = [0, 0, 0]
    numbers = []
    for slot, rec in rows.items():
        require(type(rec) is dict and rec.keys() == {"issue", "usage", "alerts"})
        require(rec["issue"] in ("", "exit", "events", "content"))
        require(type(rec["alerts"]) is list and not (rec["issue"] and rec["alerts"]))
        usage = rec["usage"]
        if usage is None:
            require(bool(rec["issue"]))
        else:
            require(type(usage) is list and len(usage) == 3)
            require(
                all(type(n) is int and n >= 0 for n in usage) and usage[2] <= usage[0]
            )
            costs = [x + y for x, y in zip(costs, usage, strict=True)]
        alerts = [mapped(slot, x) for x in rec["alerts"]]
        reasons.update(x[-1] for x in rec["alerts"])
        numbers.append(len(alerts))
        group[slot] = [{"issue": rec["issue"], "alerts": alerts}]
    out = first.review(group, screen)
    require(sum(reasons.values()) == out["counts"]["alerts"])
    return {
        **out,
        "reasons": dict(reasons),
        "most": max(numbers),
        "warned": sum(n > 0 for n in numbers),
        "cost": costs,
    }


def summarize(records, folder=first.ROOT):
    plan = task.design()
    require(type(records) is dict and records.keys() == plan.keys())
    screen = h.get(folder / "HISTORY_SCREEN.json")
    first.links.compare(screen, folder / "HANDOFF_ROUTES.csv")
    groups = {(a, r): {} for a in task.ARMS for r in (1, 2)}
    for k, (slot, arm, rep) in plan.items():
        groups[arm, rep][slot] = records[k]
    result = {}
    for arm in task.ARMS:
        runs = [review(groups[arm, r], screen) for r in (1, 2)]
        stable = sorted(set(runs[0]["first"]) & set(runs[1]["first"]))
        result[arm] = {
            "runs": runs,
            "stable": stable,
            "sites": sorted({screen[s]["case"] for s in stable}),
        }
    return result


def read(folder=first.ROOT):
    return summarize(h.get(folder / "HISTORY_SPECIFIC.json"), folder)


if __name__ == "__main__":
    print(h.encode(read()))
