"""R414. Resolve the frozen candidates against the R412 record and R413 choices."""

from scripts import metric_streak as model
from scripts import metric_streak_score as scorer
from scripts import peer_flow as peer
from scripts import telecom_coverage_result as history

DOC = model.DOC.with_name("METRIC_STREAK_RESULT.json")
DIGEST = "b1f9e94a89ca5c6508c30720fd1b1d9bb5462c935f1da712e92acab064adc394"
h, need = model.h, model.need


def collect():
    packet = model.verified()
    labels = history.verified()
    flow = {k: v["all"]["peer"] for k, v in peer.verified()["pages"].items()}
    s = scorer.score(
        packet["pages"], labels["labels"], flow, labels["crosses_day_start"]
    )
    return {"sources": [model.DIGEST, history.DIGEST, peer.DIGEST], "score": s}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    s = verified()["score"]
    print(s["all"]["methods"], s["gate"])
    print(s["unlabelled"]["by_level"])
    for k, v in model.verified()["pages"].items():
        x = v["picks"]["share"]
        row = v["rows"].get(x)
        print(
            k,
            x,
            v["ties"]["share"],
            [row[z] for z in ("hits", "testable", "eligible", "stable")]
            if row
            else None,
            v["picks"]["absolute"],
        )
