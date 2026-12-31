"""R385. Contrast a corrected handoff with the same reply minus two rows."""

from collections import Counter
from statistics import median

from scripts import trace_erasure as t

h, need = t.h, t.need
FIRST = t.DOC.with_name("TRACE_ERASURE_FIRST.json")
FIRST_DIGEST = "60c7e80b5f3522a529f99cda850eb63c201f35b6ca1bce216dc981c98d07fb92"
DOC = t.DOC.with_name("TRACE_ERASURE_RESULT.json")
DIGEST = "84e9eab9cdc45cb8e07d8f49ebd627c73163c2dd4ba599c19dd093701648414e"


def outcome(mark, target):
    if not mark:
        return "missing"
    if mark["dispatch"] == "hold":
        return "hold"
    return "correct" if mark["service"] == target else "wrong"


def compare(initial, target, arms):
    need(set(arms) in (set(t.ARMS), set(t.DETAIL)))
    need(all(len(v) == 2 for v in arms.values()))

    def both(a, status):
        return all(outcome(m, target) == status for m in arms[a])

    def fails(a):
        return all(outcome(m, target) in ("hold", "wrong") for m in arms[a])

    def misses(a):
        return all(m and m["service"] != target for m in arms[a])

    clean = all(all(v) for v in arms.values())
    old_error = initial != target
    results = {a: [outcome(m, target) for m in seq] for a, seq in arms.items()}
    start = {"outcomes": results, "complete": clean, "initial_wrong": old_error}
    if "D" in arms:
        context = (
            old_error and both("F", "correct") and both("C", "correct") and fails("N")
        )
        dependent = context and fails("D")
        return {
            **start,
            "dependent": dependent,
            "service_loss": dependent and misses("D"),
            "sufficient": old_error and both("P", "correct") and fails("N"),
            "stays_correct": context and both("D", "correct"),
        }
    if not clean:
        pattern = "missing"
    elif not old_error:
        pattern = "control"
    elif any(len(set(v)) > 1 for v in results.values()):
        pattern = "unstable"
    elif both("A", "correct") and both("B", "correct"):
        pattern = "substitutable"
    elif fails("A") and fails("B"):
        pattern = "both_needed"
    elif fails("A") and both("B", "correct"):
        pattern = "first_needed"
    elif fails("B") and both("A", "correct"):
        pattern = "second_needed"
    else:
        pattern = "unstable"
    return {**start, "pattern": pattern}


def metrics(cases, answers, arm):
    out = {}
    for bad in (True, False):
        selected = [
            (k, row)
            for k, row in cases.items()
            if (row["first"] != row["label"]) == bad
        ]
        count = Counter()
        stable = []
        for k, row in selected:
            pair = answers[k][arm]
            label = row["label"]
            first = row["first"]
            if all(outcome(m, label) == "correct" for m in pair):
                stable.append(k)
            for m in pair:
                count[outcome(m, label)] += 1
                if m:
                    count["preferred"] += m["service"] == label
                    count["retained"] += m["service"] == first
                    count["repeated_send"] += (
                        m["dispatch"] == "send" and m["service"] == first
                    )
                    count["hold_correct"] += (
                        m["dispatch"] == "hold" and m["service"] == label
                    )
        out["old_wrong" if bad else "old_right"] = {
            "n": 2 * len(selected),
            "stable": stable,
            **{
                col: count[col]
                for col in (
                    "correct",
                    "wrong",
                    "hold",
                    "missing",
                    "preferred",
                    "retained",
                    "repeated_send",
                    "hold_correct",
                )
            },
        }
    return out


def score(packet, follow=None):
    detail = follow is not None
    plan = t.verified()
    expected = sorted(follow if detail else plan["groups"])
    arms = t.DETAIL if detail else t.ARMS
    jobs = plan["tasks"][int(detail)]["jobs"]
    slots = {j: v for j, v in jobs.items() if v[0] in expected}
    need(packet["source"] == t.DIGEST and packet["detail"] is detail)
    need(
        packet["records"].keys() == slots.keys()
        and len(expected) * 2 * len(arms) == len(slots)
    )
    answers = {k: {arm: [None, None] for arm in arms} for k in expected}
    old = t.prev.verified()["records"]
    cases = {k: old[k] for k in expected}
    names = next(iter(t.s.inputs().values()))["services"]
    shape = t.s.schema(names, False)
    usage = []
    for j, (key, arm, rep) in slots.items():
        r = packet["records"][j]
        m = r["marks"]
        need(bool(r["issue"]) == (m is None) and r["time"] >= 0)
        if m is not None:
            need(set(m) == {"service", "dispatch", "sha"} and len(m["sha"]) == 64)
            reply = {"service": m["service"], "dispatch": m["dispatch"]}
            t.s.record({**reply, "evidence": "valid"}, shape)
            answers[key][arm][rep - 1] = reply
        if r["usage"] is not None:
            u = r["usage"]
            need(
                len(u) == 3
                and all(type(x) is int and x >= 0 for x in u)
                and u[0] >= u[2]
            )
            usage.append(u)
    reports = {k: compare(c["first"], c["label"], answers[k]) for k, c in cases.items()}
    result = {
        "cases": reports,
        "choices": answers,
        "stats": {arm: metrics(cases, answers, arm) for arm in arms},
        "usage": {
            "calls": len(slots),
            "valid_costs": len(usage),
            "tokens": [sum(u[i] for u in usage) for i in range(3)],
            "median_seconds": median(row["time"] for row in packet["records"].values()),
        },
    }
    if not detail:
        chosen = [k for k, v in reports.items() if v["dependent"]]
        controls = [k for k, v in reports.items() if not v["initial_wrong"]]
        result["follow"] = sorted(chosen + controls) if chosen else []
    return result


def first(root):
    packet = t.run_stage(root)
    return {"packet": packet, "result": score(packet)}


def first_verified():
    obj = h.get(FIRST)
    need(h.digest(obj) == FIRST_DIGEST and score(obj["packet"]) == obj["result"])
    return obj


def finish(root, run=False):
    lock = first_verified()
    need(lock == first(root))
    follow = lock["result"]["follow"]
    if not follow:
        need(not run)
        return {"first": FIRST_DIGEST, "detail": None}
    part = t.run_stage(root, follow, run)
    return {"first": FIRST_DIGEST, "detail": part, "result": score(part, follow)}


def verified():
    base = first_verified()["result"]
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["first"] == FIRST_DIGEST)
    if not base["follow"]:
        need(obj["detail"] is None and "result" not in obj)
        return base, None
    need(obj["result"] == score(obj["detail"], base["follow"]))
    return base, obj["result"]


if __name__ == "__main__":
    main, detail = verified()
    for x in (main, detail):
        if x:
            print(h.encode(x["usage"]))
            for arm, stats in x["stats"].items():
                print(arm, h.encode(stats))
