"""R446. Register the proposed evidence route separately from the suspected owner."""

from collections import Counter

from scripts import route_choice as t
from scripts import stall_handoff_first as prev

h, need = t.h, t.need
DOC = t.DOC.with_name("ROUTE_REGISTRATION.json")
DIGEST = "a95066595cc3ff484616826837cfb9f79bb649642070d73b57d0ebd09b33907b"
TYPES = {"A": "cart", "B": "redis", "C": "path", "H": "normal"}


def audit(task, part, follow=False):
    need(
        part["seal"] == task.seal()
        and part["jobs"] == task.jobs
        and part["records"].keys() == task.jobs.keys()
    )
    valid = {}
    cost = {
        "attempts": len(task.jobs),
        "issues": Counter(),
        "usage_known": 0,
        "tokens": [0, 0, 0],
    }
    for j, job in task.jobs.items():
        item = part["records"][j]
        v = item["marks"]
        need(item["time"] >= 0)
        if item["usage"] is not None:
            cost["usage_known"] += 1
            for i, n in enumerate(item["usage"]):
                need(type(n) is int and n >= 0)
                cost["tokens"][i] += n
        if item["issue"]:
            need(v is None)
            cost["issues"][item["issue"]] += 1
            continue
        obj = {"evidence": "checked", **{k: x for k, x in v.items() if k != "sha"}}
        if follow:
            t.old.mark(obj, True)
        else:
            t.first_mark(obj)
        need(len(v["sha"]) == 64 and int(v["sha"], 16) >= 0)
        valid[tuple(job)] = v
    cost["seconds"] = round(sum(r["time"] for r in part["records"].values()), 3)
    cost["valid"] = len(valid)
    return valid, cost


def actual():
    return {
        str(r["seq"]): TYPES[r["arm"]] for r in t.source.verified()["formal"]["rows"]
    }


def owner(v, target):
    return v["check"] == ("none" if target == "normal" else target)


def grade(v, target):
    f = prev.flags(v, target)
    return {
        "first_ok": owner(v, target),
        "mistakes": [k for k, x in f.items() if x],
        "explicit": v["confirmed"] in t.old.ENDS,
        "conflict": v["confirmed"] in t.old.ENDS and v["confirmed"] == v["excluded"],
    }


def request(plan, k, rep, v):
    return "stop" if v["lookup"] == "stop" else plan["menus"][k][rep][v["lookup"]]


def analyze(plan, part):
    valid, cost = audit(t.stage(plan["items"], plan["first"], plan["menus"]), part)
    counts = {label: Counter() for label in TYPES.values()}
    calls = actual()
    table = {}
    missing = []
    for k, paper in plan["items"].items():
        target = calls[k]
        active = paper["slow"]
        need(active == (target in ("path", "redis")))
        info = counts[target]
        table[k] = {"target": target, "marks": {}}
        for rep in ("1", "2"):
            v = valid.get((k, rep, "first"))
            if v is None:
                info["missing"] += 1
                if active:
                    missing.append([k, rep])
                continue
            how = request(plan, k, rep, v)
            g = grade(v, target)
            info["valid"] += 1
            info[how] += 1
            info["check_" + v["check"]] += 1
            info["good"] += g["first_ok"]
            info["error"] += bool(g["mistakes"])
            info["explicit"] += g["explicit"]
            info["conflict"] += g["conflict"]
            info.update(g["mistakes"])
            table[k]["marks"][rep] = {**v, "route": how, **g}
        if len(table[k]["marks"]) == 2:
            u, z = table[k]["marks"].values()
            info["changed"] += u["route"] != z["route"]
            info["twice_direct"] += u["route"] == z["route"] == "direct"
            info["twice_good"] += u["first_ok"] and z["first_ok"]
    return {
        "table": table,
        "counts": counts,
        "cost": cost,
        "missing_active": missing,
        "advance": not missing,
    }


def collect(root):
    plan = t.verified()
    part = t.initial(root)
    return {"plan": t.DIGEST, "part": part, "result": analyze(plan, part)}


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["plan"] == t.DIGEST
        and doc["result"] == analyze(t.verified(), doc["part"])
    )
    return doc


def review_task():
    plan = t.verified()
    first = verified()
    need(first["result"]["advance"])
    before = {
        (k, rep): v
        for k, d in first["result"]["table"].items()
        for rep, v in d["marks"].items()
    }
    return plan, t.stage(plan["items"], plan["review"], plan["menus"], before)


def play(root, run=False):
    plan, task = review_task()
    return t.base.launch(plan, task, root / t.FOLDER / "review", run)


if __name__ == "__main__":
    result = verified()["result"]
    print(h.encode({k: v for k, v in result.items() if k != "table"}))
