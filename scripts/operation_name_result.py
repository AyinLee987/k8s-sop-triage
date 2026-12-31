"""R407. Compare repeated and masked judgments on the same tickets."""

from statistics import median

from scripts import operation_name_run as run
from scripts import operation_name_score as scorer
from scripts import ticket_follow_run as previous

t, h, need = run.t, run.h, run.need
first = t.old.traces.first
DOC = t.DOC.with_name("OPERATION_NAME_RESULT.json")
DIGEST = "dcc80bcd4c548357f162f3d076cf5c5d753541945c89c66f72f7ec05662e4fec"


def exposure(groups, keys):
    """Check where matched names appeared and the residual prompt-length change."""
    if not keys:
        return {}
    summary = {}
    for arm in ("X", "C"):
        ranks = [groups[k]["ranks"][arm] for k in keys]
        delta = [groups[k]["chars_delta"][arm] for k in keys]
        rows = [i for v in ranks for i in v]
        summary[arm] = {
            "rows": len(rows),
            "first": sorted(k for k in keys if 1 in groups[k]["ranks"][arm]),
            "median_rank": median(rows),
            "chars_delta": [min(delta), median(delta), max(delta)],
        }
    need(summary["X"]["rows"] == summary["C"]["rows"])
    return summary


def report(plan, replies, usage, old, labels):
    groups = plan["groups"]
    outcome = scorer.score(
        {k: p["group"] for k, p in groups.items()}, old, replies, labels
    )
    matched = sorted(k for k, v in groups.items() if "C" in v["ranks"])
    need(sorted(set(groups) - set(matched)) == outcome["unmatched_C"])
    need(usage["total"] == len(matched) + 2 * len(groups))
    need(
        usage["valid"]
        == usage["total"] - sum(len(outcome["missing"][a]) for a in "OXC")
    )
    return {
        "sources": [run.DIGEST, previous.DIGEST, first.DIGEST],
        "usage": usage,
        "matched": exposure(groups, matched),
        "complete": exposure(groups, outcome["main"]["ids"]),
        "score": outcome,
    }


def collect():
    replies, usage = run.verified()
    old = previous.verified()[0]
    return report(t.verified(), replies, usage, old, first.verified()["labels"])


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    result = verified()
    print(result["usage"], result["complete"])
    score = result["score"]
    for name in ("all", "main"):
        v = score[name]
        print(name, v["n"], v["arms"])
        for p, counts in v["pairs"].items():
            print(
                p,
                len(counts["gain"]),
                len(counts["loss"]),
                counts["net"],
                counts["new_wrong_send"],
            )
        print(v["opportunity"], v["stable_fix"], v["stable_reverse"])
    print(score["gate"])
