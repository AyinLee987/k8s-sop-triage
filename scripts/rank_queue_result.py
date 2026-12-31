"""R382. Match the archived replies to the locked queue only after selection."""

from collections import Counter

from scripts import queue_score as old
from scripts import rank_placebo_metrics as metrics
from scripts import rank_queue as queue

h, need = queue.h, queue.need
DOC = queue.DOC.with_name("RANK_QUEUE_RESULT.json")
DIGEST = "a235bf75de809c570644b6d417deed41754a42291018a882c754eae9fd199e69"


def detail(archives, labels):
    def pair(x, y):
        return {
            k
            for k, row in archives.items()
            if row[x]["reason"] is None and row[y]["reason"] is None
        }

    def counts(a, b):
        valid = pair(a, b)
        repeated = sorted(
            k for k in valid if archives[k][a]["metric"] == archives[k][b]["metric"]
        )
        return {
            "valid": sorted(valid),
            "same": repeated,
            "leaders": dict(
                sorted(Counter(archives[k][a]["metric"] for k in repeated).items())
            ),
        }

    return {
        "before_after": counts("before", "after"),
        "before_original": counts("before", "original"),
        "disjoint": counts("control", "short"),
        "leaders": {
            name: dict(
                sorted(
                    Counter(
                        r[name]["metric"]
                        for r in archives.values()
                        if r[name]["reason"] is None
                    ).items()
                )
            )
            for name in queue.windows.WINDOWS
        },
        "first_errors": {
            k: {w: [r["reason"], r.get("metric")] for w, r in archives[k].items()}
            for k in labels
        },
    }


def collect():
    plan = queue.verified()
    windows = queue.windows.verified()
    score = old.verified()["score"]
    result = metrics.measure(score["cases"], plan["queues"])
    ref = result["plain"]["methods"]["priority"]
    need(ref["hits"] == score["totals"]["priority"]["hits"])
    need(ref["send_right"] == score["totals"]["priority"]["send"]["hits"])
    return {
        "source": queue.DIGEST,
        "archive": old.DIGEST,
        "time": detail(windows, result["old_wrong"]),
        "result": result,
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj


if __name__ == "__main__":
    outcome = verified()["result"]
    for name, r in outcome["plain"]["methods"].items():
        print(name, r["hits"], r["send_right"], r["send_wrong"], r["hold"], r["net"])
    print(h.encode(outcome["decision"]))
