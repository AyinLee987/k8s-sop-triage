"""R329. Reconcile blind tickets and paired continuations without model-based grading."""

from math import comb

from scripts import priority_review_score as costs
from scripts import queue_sessions as s

h, need = s.h, s.need
DOC = s.DOC / "QUEUE_RESULTS.json"
DIGEST = "0c86602b93d113ab3f791f4fb38fee8422d96fa84a2f980f22ec008b809c0370"


def random_counts(gain, loss, neutral, budget):
    """Exact fixed-size lottery on the observed rows, not an independent test set."""
    population = gain + loss + neutral
    need(min(gain, loss, neutral, budget) >= 0 and budget <= population)
    dist = {}
    for g in range(min(gain, budget) + 1):
        for l in range(min(loss, budget - g) + 1):
            if 0 <= budget - g - l <= neutral:
                n = comb(gain, g) * comb(loss, l) * comb(neutral, budget - g - l)
                dist[g - l] = dist.get(g - l, 0) + n
    need(sum(dist.values()) == comb(population, budget))
    return [[k, str(v)] for k, v in sorted(dist.items())]


def diagnostics(pages, score):
    cases = score["cases"]
    totals = score["totals"]
    base = totals["plain"]["hits"]
    all_changes = totals["extra"]["vs_plain"]
    g, l = all_changes["gain"], all_changes["loss"]
    lottery = random_counts(g, l, len(cases) - g - l, score["selection"]["budget"])
    expected = score["random"]["expected_hits"]
    count = sum(int(n) for _, n in lottery)
    need(
        sum((base + d) * int(n) for d, n in lottery) * expected[1]
        == expected[0] * count
    )
    less = sum(int(n) for d, n in lottery if base + d < totals["priority"]["hits"])
    full = [k for k in pages if pages[k]["samples"] == [s.source.WINDOW] * 2]
    summary = {
        m: {
            "hits": sum(cases[k]["hits"][m] for k in full),
            "selected": sum(m in cases[k]["selected"] for k in full),
        }
        for m in s.policy.METHODS
    }
    return {
        "lottery": lottery,
        "probability_at_least_priority": (count - less) / count,
        "complete_windows": {
            "n": len(full),
            "methods": summary,
            "excluded": sorted(pages.keys() - set(full)),
        },
    }


def build(pages, plan, last, truth):
    need(plan["input"] == s.INPUT)
    need(h.digest(truth) == h.get(s.PAGES)["truth_digest"])
    first, chosen = s.selection(pages, plan["first"])
    need(chosen == plan["policies"])
    expected = [
        (k, arm) for k, v in first.items() if v is not None for arm in s.BRANCHES
    ]
    need(last["seal"] == plan["continuation"] and last["jobs"] == plan["order"])
    records = s.unpack(last, next(iter(pages.values()))["services"], expected, False)
    results = {k: {arm: records.get((k, arm)) for arm in s.BRANCHES} for k in pages}
    score = s.policy.score(pages, first, results, truth)
    need(score["selection"] == chosen)
    return {
        "score": score,
        "diagnostics": diagnostics(pages, score),
        "usage": {
            "first": costs.costs(plan["first"]["records"]),
            "second": costs.costs(last["records"]),
        },
    }


def recover(root):
    last = s.finish(root)
    truth = h.get(root / "re2ops329" / "labels.json")
    result = build(s.inputs(), s.verified(), last, truth)
    return {"source": s.DIGEST, "last": last, "truth": truth, "result": result}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["source"] == s.DIGEST)
    result = build(s.inputs(), s.verified(), obj["last"], obj["truth"])
    need(result == obj["result"])
    return result


if __name__ == "__main__":
    report = verified()
    score = report["score"]
    for name, r in score["totals"].items():
        change = r.get("vs_plain", {})
        print(
            name, r["hits"], r["n"], r["reads"], change.get("gain"), change.get("loss")
        )
    print(h.encode(score["decision"]))
    print(h.encode(report["diagnostics"]))
    print(h.encode(report["usage"]))
