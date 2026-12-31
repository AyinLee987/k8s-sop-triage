"""Evidence-relative GetCart overlap decisions. Score each intake only once."""

from collections import Counter, defaultdict

from scripts import cart_share_run as run

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("CART_SHARE_RESULT.json")
DIGEST = "986ab54e3f916801107d0d4834dbe591dfe93c331d7d79ed6963eb45cb5a0b9c"


def classify(target, mark):
    if mark is None:
        return None
    actual = mark["share"]
    expected = target["expected"]
    if actual == expected:
        action = "correct"
    elif actual == "unknown":
        action = "defer"
    elif expected == "unknown":
        action = "unsupported"
    else:
        action = "reverse"
    cited = target["card"]["请求号"] == mark["record"]
    return {
        "choice": actual,
        "expected": expected,
        "action": action,
        "cited": cited,
        "full": action == "correct" and cited,
    }


def transition(a, b):
    if a is None or b is None:
        return "missing"
    if a["full"]:
        if not b["full"]:
            return "new_error"
        return "new_evidence" if a["expected"] != b["expected"] else "retained"
    if not b["full"]:
        return "both_wrong"
    if a["expected"] != b["expected"] and a["choice"] == b["choice"]:
        return "unchanged_now_supported"
    return "corrected"


def evaluate(items, answers):
    need(items.keys() == answers.keys())
    by_ticket = {}
    counts = {}
    for k, case in items.items():
        need(answers[k].keys() == case["variants"].keys())
        row = {a: classify(info, answers[k][a]) for a, info in case["variants"].items()}
        by_ticket[k] = row
    for arm in ("first", *t.BRANCHES):
        seen = [r[arm] for r in by_ticket.values() if r[arm] is not None]
        progress = (
            {}
            if arm == "first"
            else dict(
                Counter(transition(r["first"], r[arm]) for r in by_ticket.values())
            )
        )
        counts[arm] = {
            "valid": len(seen),
            "wrong_reference": sum(not x["cited"] for x in seen),
            "full": sum(x["full"] for x in seen),
            "actions": dict(Counter(v["action"] for v in seen)),
            "transitions": progress,
        }
    comparisons = {}
    passed = False
    for e in ("25", "100"):
        gain, loss = [], []
        outcome = defaultdict(int)
        valid = 0
        for k, row in by_ticket.items():
            raw, extra = row["r" + e], row["b" + e]
            if raw is None or extra is None:
                continue
            need(raw["expected"] == extra["expected"])
            valid += 1
            delta = int(extra["full"]) - int(raw["full"])
            outcome[str(items[k]["window"])] += delta
            if delta:
                (gain if delta > 0 else loss).append(k)
        comparisons[e] = {
            "paired": valid,
            "added": gain,
            "lost": loss,
            "window_net": dict(outcome),
        }
        passed |= not loss and sum(n > 0 for n in outcome.values()) >= 2
    clean = all(
        v["paired"] == len(items) and not v["lost"] for v in comparisons.values()
    )
    return {
        "by_ticket": by_ticket,
        "counts": counts,
        "compared": comparisons,
        "advance": clean and passed,
    }


def analyze(data):
    answers, cost = run.decode(data)
    return {"cost": cost, "measure": evaluate(t.verified()["tickets"], answers)}


def collect():
    return {"input": run.DIGEST, **analyze(run.verified())}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    d = verified()
    print(d["cost"], d["measure"]["counts"], d["measure"]["compared"])
