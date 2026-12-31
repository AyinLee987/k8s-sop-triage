"""R448. Separate explicit exclusion from prioritizing another team."""

from collections import Counter

from scripts import cart_independent as t
from scripts.route_registration import audit

h, need = t.h, t.need
DOC = t.DOC.with_name("CART_INDEPENDENT_FIRST.json")
DIGEST = "d879983eb12f038404fe038c088fccc6b60ddfe849a477bc88e0259d17ac9a47"


def analyze(plan, part):
    valid, cost = audit(t.stage(plan["items"], plan["first"]), part)
    groups = plan["groups"]
    counts = {k: Counter() for k in sorted(set(groups.values()))}
    pairs = {}
    repeated = []
    missing = []
    measured = {str(v["seq"]): v for v in t.source.verified()["formal"]["rows"]}
    for k, g in groups.items():
        stats = counts[g]
        stalled = "A" in t.source.host.PLAN[g]
        alert = measured[k]["health_ns"] >= 100_000_000
        pair = [valid.get((k, r, "first")) for r in ("1", "2")]
        pairs[k] = {"arm": g, "cart_stalled": stalled, "alert": alert, "marks": pair}
        if g == "D" and all(v and v["cart"] == "excluded" for v in pair):
            repeated.append(k)
        if g in ("D", "b") and not all(pair):
            missing.append(k)
        for v in pair:
            stats["keep_all"] += 1
            stats["warn"] += alert
            if not v:
                stats["missing"] += 1
                continue
            tag = v["cart"]
            active = v["follow"] == "yes"
            stats["valid"] += 1
            stats[tag] += 1
            stats["continue"] += active
            stats["false_exclusion"] += stalled and tag == "excluded"
            stats["false_claim"] += not stalled and tag == "observed"
            stats["excluded_but_follow"] += tag == "excluded" and active
            stats["open_but_drop"] += tag == "open" and not active
        stats["twice_excluded"] += all(v and v["cart"] == "excluded" for v in pair)
        stats["twice_continue"] += all(v and v["follow"] == "yes" for v in pair)
    return {
        "counts": counts,
        "table": pairs,
        "repeated": repeated,
        "missing": missing,
        "cost": cost,
        "advance": not missing and len(repeated) >= 2,
    }


def collect(root):
    p = t.verified()
    part = t.play(root)
    return {"plan": t.DIGEST, "part": part, "result": analyze(p, part)}


def verified():
    d = h.get(DOC)
    need(
        h.digest(d) == DIGEST
        and d["plan"] == t.DIGEST
        and d["result"] == analyze(t.verified(), d["part"])
    )
    return d


def review_task():
    d = verified()["result"]
    need(d["advance"])
    p = t.verified()
    before = {
        (k, str(i)): v
        for k, row in d["table"].items()
        for i, v in enumerate(row["marks"], 1)
    }
    return p, t.stage(p["items"], p["later"], before)


def play(root, run=False):
    plan, task = review_task()
    return t.base.launch(plan, task, root / t.FOLDER / "review", run)


if __name__ == "__main__":
    print(h.encode({k: v for k, v in verified()["result"].items() if k != "table"}))
