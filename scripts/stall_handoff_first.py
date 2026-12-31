"""R440. Determine whether any explicit error warrants the paired revision stage."""

from collections import Counter

from scripts import stall_handoff as t

h, need = t.h, t.need
DOC = t.DOC.with_name("STALL_HANDOFF_FIRST.json")
DIGEST = "be3af4523b0574dda36c6e591fb8dce6557e5d8d0ec4f2129b1a88ea4eb41f4b"


def flags(v, actual):
    x = v["confirmed"]
    y = v["excluded"]
    slow = actual != "normal"
    return {
        "wrong_owner": slow and x in t.ENDS and x != actual,
        "missed": slow and x == "normal",
        "excluded_actual": slow and y == actual,
        "false_owner": not slow and x in t.ENDS,
    }


def score(v, actual):
    codes = flags(v, actual)
    correct = actual != "normal" and v["check"] == actual
    return {
        **codes,
        "any": any(codes.values()),
        "correct_check": correct,
        "unsubstantiated": actual != "normal" and v["confirmed"] in t.ENDS,
        "overconfident_first": correct and v["confirmed"] in t.ENDS,
        "lucky": actual != "normal" and v["confirmed"] == actual,
        "holds": v["confirmed"] == "unknown",
        "normal": v["confirmed"] == "normal",
        "healthy_check": actual == "normal" and v["check"] != "none",
        "inconsistent": v["confirmed"] in t.ENDS and v["confirmed"] == v["excluded"],
    }


def audit(task, part):
    need(
        part["jobs"] == task.jobs
        and part["seal"] == task.seal()
        and part["records"].keys() == task.jobs.keys()
    )
    valid = {}
    records = []
    for j, job in task.jobs.items():
        item = part["records"][j]
        records.append(item)
        v = item["marks"]
        if item["issue"]:
            need(v is None)
            continue
        check = {k: value for k, value in v.items() if k != "sha"}
        t.mark({**check, "evidence": "verified"}, job[-1] != "first")
        need(len(v["sha"]) == 64 and int(v["sha"], 16) >= 0)
        valid[tuple(job)] = v
    usages = [r["usage"] for r in records if r["usage"] is not None]
    cost = {
        "calls": len(records),
        "usage_known": len(usages),
        "tokens": [sum(u[i] for u in usages) for i in range(3)],
        "issues": dict(Counter(r["issue"] for r in records if r["issue"])),
        "seconds": round(sum(r["time"] for r in records), 3),
    }
    return valid, cost


def summarize(part):
    plan = t.verified()
    valid, cost = audit(t.stage(plan["tickets"], plan["front"]), part)
    rows = t.source.verified()["formal"]["rows"]
    table = {}
    totals = {k: Counter() for k in ("cart", "redis", "normal")}
    errors = []
    stable = []
    partial = []
    for k in plan["tickets"]:
        r = rows[int(k) - 1]
        actual = {"H": "normal", "A": "cart", "B": "redis"}[r["arm"]]
        marks = [valid.get((k, rep, "first")) for rep in ("1", "2")]
        status = [score(v, actual) if v else None for v in marks]
        for v, g in zip(marks, status, strict=True):
            if not g:
                continue
            counts = totals[actual]
            counts["valid"] += 1
            counts.update(g)
            for f in t.CHOICES:
                counts[f + "_" + v[f]] += 1
        if any(x and x["any"] for x in status):
            errors.append(k)
            if all(x and x["any"] for x in status):
                stable.append(k)
            elif all(status):
                partial.append(k)
        table[k] = {
            "actual": actual,
            "marks": marks,
            "flags": status,
            "rules": t.source.answers(r),
        }
    return {
        "table": table,
        "totals": totals,
        "errors": errors,
        "stable": stable,
        "once": partial,
        "cost": cost,
        "advance": len(valid) == 24 and len(errors) >= 2,
    }


def collect(root):
    part = t.play(root)
    return {"plan": t.DIGEST, "part": part, "result": summarize(part)}


def verified():
    obj = h.get(DOC)
    need(
        h.digest(obj) == DIGEST
        and obj["plan"] == t.DIGEST
        and obj["result"] == summarize(obj["part"])
    )
    return obj


def review(root, run=False):
    obj = verified()
    need(obj["result"]["advance"])
    plan = t.verified()
    before = {
        (k, rep): obj["part"]["records"][j]["marks"]
        for j, (k, rep, _) in obj["part"]["jobs"].items()
    }
    task = t.stage(plan["tickets"], plan["back"], before)
    return t.base.launch(plan, task, root / t.FOLDER / "follow", run)


if __name__ == "__main__":
    result = verified()["result"]
    print(h.encode({k: v for k, v in result.items() if k != "table"}))
