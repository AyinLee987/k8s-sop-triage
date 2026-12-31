"""R339. Score frozen two-step diagnoses separately from the release review."""

import re
from collections import Counter

from scripts import witness_cost as cost
from scripts import witness_sessions as s
from scripts import witness_steps as steps

h, need = s.h, s.need
DOC = s.DOC.with_name("WITNESS_RESULTS.json")
DIGEST = "188ce53e69ba6a1d8f8a4c0347eda3bbdb354403b25627f608881030ccfea874"


def cases():
    old = h.get(s.source.DOC)
    need(h.digest(old) == s.source.DIGEST)
    original, labels, _ = s.source.stitch(old["last"])
    logs = s.lock.logs.verified()
    _, pages = s.r.data.prepare()
    rows = {}
    for k, record in sorted(original.items()):
        for mode in ("T", "M"):
            initial, last = record[mode], record[mode + "L"]
            emitter, _, _, after, _ = pages[k][mode][0]
            named = logs[k]["services"].get(emitter)
            rows[k + mode] = {
                "target": labels[k]["service"],
                "first": initial["service"],
                "final": last["service"],
                "send": last["dispatch"] == "send",
                "emitter": emitter,
                "errors": after[1],
                "hits": named[1][1] if named and named[1][0] else None,
            }
    return rows


def read(block, plan):
    part, times = block["part"], block["seconds"]
    need(
        part["seal"] == plan["seal"]
        and h.encode(part["jobs"]) == h.encode(plan["jobs"])
    )
    need(
        list(times) == list(part["jobs"])
        and all(type(x) in (int, float) and x >= 0 for x in times.values())
    )
    rows = {}
    for (k, mode, a), z in s.lock.audit.marks(part):
        key = k + mode
        group = rows.setdefault(key, {})
        need(a in s.ARMS and a not in group)
        if z is not None:
            need(z.keys() == {"wrong", "approve", "sha"} and z["wrong"] in s.STEPS)
            need(
                z["approve"] in ("yes", "no") and re.fullmatch("[a-f0-9]{64}", z["sha"])
            )
        group[a] = z
    need(all(set(x) == set(s.ARMS) for x in rows.values()))
    return rows


def analyze(rows, answers):
    need(rows.keys() == answers.keys())
    locations = {
        k: {a: x["wrong"] if x else None for a, x in group.items()}
        for k, group in answers.items()
    }
    votes = {
        k: {a: (x["approve"] == "yes") if x else None for a, x in group.items()}
        for k, group in answers.items()
    }
    loc = steps.compare(rows, locations)
    price = cost.calculate(rows, votes)
    both = {}
    for arm in s.ARMS:
        stops = price["methods"][arm]
        exact = set(loc["methods"][arm]["keys"]["located_release"])
        both[arm] = sorted(exact.intersection(stops["caught_keys"]))
    oracle = Counter(steps.truth(x) for x in rows.values())
    return {
        "patterns": {k: oracle[k] for k in steps.TRUE},
        "location": loc,
        "release": price,
        "both": both,
        "advance": loc["passed"] and price["gate"]["passed"],
    }


def evaluate(block):
    data = read(block, s.verified())
    c = cases()
    need(c.keys() == data.keys() and len(data) == 60)
    result = {"cost": s.source.cost(block)}
    for scope in ("T", "M", "all"):
        keys = sorted(k for k in data if scope == "all" or k.endswith(scope))
        result[scope] = analyze({k: c[k] for k in keys}, {k: data[k] for k in keys})
    return result


def recover(root):
    block = s.recover(root)
    return {"plan": s.DIGEST, "block": block, "result": evaluate(block)}


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc["plan"] == s.DIGEST)
    need(h.encode(doc["result"]) == h.encode(evaluate(doc["block"])))
    return doc["result"]


if __name__ == "__main__":
    doc = verified()
    print(h.encode(doc["cost"]))
    for scope in ("T", "M", "all"):
        d = doc[scope]
        release = d["release"]
        print(scope, d["patterns"], release["send"], release["wrong"], d["advance"])
        for a, r in d["location"]["methods"].items():
            print(
                a,
                *(
                    r[k]
                    for k in (
                        "exact",
                        "earliest",
                        "identified_error",
                        "missed",
                        "false_alarm",
                        "moved",
                        "unknown",
                        "missing",
                        "impossible",
                    )
                ),
                d["both"][a],
            )
        for a, r in release["methods"].items():
            print(
                a,
                *(
                    r[k]
                    for k in (
                        "caught",
                        "missed",
                        "blocked",
                        "kept",
                        "hold_right",
                        "hold_wrong",
                    )
                ),
                r["caught_cases"],
            )
        print(release["gate"])
