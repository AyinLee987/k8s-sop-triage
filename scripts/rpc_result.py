"""R337. Pair each service decision with its own control and report dispatch costs."""

from collections import Counter
from statistics import median

from scripts import method_result as references
from scripts import rpc_lock as lock
from scripts import rpc_score as metrics

h, need = lock.h, lock.need
DOC = lock.DOC.with_name("RPC_RESULTS.json")
DIGEST = "b99098bda85dcda0e440beda96e97d9d803423ecc9d4dcba9fe128b1adfca558"


def cheap(rules, labels):
    need(rules.keys() == labels.keys())
    report = {}
    for key in ("emitter", "operation", "increase", "lines", "rate"):
        answered = {k for k, x in rules.items() if x[key]}
        right = {k for k in answered if rules[k][key] == labels[k]["service"]}
        report[key] = {
            "n": len(labels),
            "answered": len(answered),
            "hits": len(right),
            "wrong": sorted(answered - right),
            "missing": sorted(set(rules) - answered),
        }
    return report


def cost(block):
    parts = block["part"]["records"]
    times = list(block["seconds"].values())
    usage = [r["usage"] for r in parts.values() if r["usage"] is not None]
    issues = Counter(r["issue"] for r in parts.values() if r["issue"])
    return {
        "calls": len(parts),
        "issues": dict(sorted(issues.items())),
        "usage_recorded": len(usage),
        "tokens": [sum(u[i] for u in usage) for i in range(3)],
        "median_seconds": median(times) if times else None,
        "seconds_sum": round(sum(times), 3),
    }


def stitch(last):
    init, first = lock.registered()
    plan = lock.verified()
    labels = references.verified()["new_labels"]
    need(labels.keys() == plan["rules"].keys())
    more = lock.read(last, init["jobs"], init["seal"], plan["names"])
    joined = {
        k: {
            arm: {**ref}
            if (ref := (first if len(arm) == 1 else more).get((k, arm)))
            else None
            for arm in metrics.ARMS
        }
        for k in sorted(labels)
    }
    return joined, labels, plan


def inspect_inputs(pages, logs, labels, joined):
    """Descriptive checks only. These do not feed the score or dispatch gate."""
    need(pages.keys() == logs.keys() == labels.keys() == joined.keys())
    absent, zero, unseen = [], [], []
    front = target = total = 0
    modes = Counter()
    picked = Counter()
    for k in sorted(pages):
        truth = labels[k]["service"]
        trace = pages[k]["T"]
        first = trace[0][0]
        modes[trace[0][1]] += 1
        if truth not in {x[0] for x in trace}:
            absent.append(k)
        counts = logs[k]["services"]
        total += sum(v[1][1] for v in counts.values())
        front += counts.get("frontend", [[0, 0], [0, 0]])[1][1]
        pair = counts.get(truth)
        if pair:
            target += pair[1][1]
        if not pair or not all(row[0] for row in pair):
            unseen.append(k)
        elif pair[1][1] == 0:
            zero.append(k)
        for key, x in joined[k].items():
            if x and x["service"] == first:
                picked[key] += 1
    return {
        "operations": dict(sorted(modes.items())),
        "no_target_emitter": absent,
        "no_target_window": unseen,
        "zero_target_hits_after": zero,
        "after_hits": {"all": total, "frontend": front, "target": target},
        "picked_first_emitter": {key: picked[key] for key in metrics.ARMS},
    }


def evaluate(last):
    joined, labels, plan = stitch(last)
    coverage = {k for k, t in plan["rules"].items() if t["covered"]}
    return {
        "first": cost(h.get(lock.FIRST)["first"]),
        "review": cost(last),
        "rules": cheap(plan["rules"], labels),
        "inspection": inspect_inputs(
            lock.r.data.prepare()[1], lock.logs.verified(), labels, joined
        ),
        "score": metrics.score(joined, labels, coverage),
    }


def recover(root):
    last = lock.finish(root)
    return {
        "source": lock.FIRST_DIGEST,
        "labels": references.DIGEST,
        "last": last,
        "result": evaluate(last),
    }


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["source"] == lock.FIRST_DIGEST
        and doc["labels"] == references.DIGEST
    )
    need(h.encode(evaluate(doc["last"])) == h.encode(doc["result"]))
    return doc["result"]


if __name__ == "__main__":
    out = verified()
    print(h.encode([out["first"], out["review"]]))
    for m, d in out["rules"].items():
        print(m, d["answered"], d["hits"])
    for name, scope in out["score"].items():
        print(name, scope["n"])
        for m, row in scope["arms"].items():
            print(
                m, *[row[k] for k in ("hits", "send", "wrong_send", "hold", "missing")]
            )
        for m, row in scope["pairs"].items():
            print(
                m,
                *[
                    row[k]
                    for k in (
                        "gain",
                        "loss",
                        "base_wrong",
                        "new_wrong_send",
                        "removed_wrong_send",
                        "unpaired",
                    )
                ],
            )
        print(h.encode(scope["gate"]))
