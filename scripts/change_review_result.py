"""R408. Reconcile the repeated judgments on an identical, observed choice change."""

from scripts import change_review_run as run
from scripts import change_review_score as scorer
from scripts import ticket_audit_result as previous

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("CHANGE_REVIEW_RESULT.json")
DIGEST = "97602f59a0bc7ee45fabc13e2d3cca89de57c49a8323d40817b98dbf8e81da3b"


def report(before, after, labels, old, replies, usage):
    need(
        before.keys() >= after.keys()
        and old.keys() == {k for k, v in after.items() if v}
    )
    expected = {
        k for k, v in after.items() if v and before[k]["service"] != v["service"]
    }
    need(replies.keys() == expected)
    scored = scorer.score(before, after, labels, old, replies)
    need(usage["total"] == len(t.ARMS) * len(expected))
    need(
        usage["valid"]
        == usage["total"] - sum(len(scored["missing"][a]) for a in t.ARMS)
    )
    return {
        "sources": [
            run.DIGEST,
            previous.run.DIGEST,
            previous.first.DIGEST,
            previous.previous.run.DIGEST,
        ],
        "usage": usage,
        "score": scored,
    }


def collect():
    replies, usage = run.verified()
    before = previous.first.run.verified()[0]
    after = {k: v["A"] for k, v in previous.previous.run.verified()[0].items()}
    old = previous.run.verified()[0]
    labels = previous.first.verified()["labels"]
    return report(before, after, labels, old, replies, usage)


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


if __name__ == "__main__":
    d = verified()
    s = d["score"]
    print(d["usage"], s["missing"])
    print(s["common"])
    print(s["gate"], s["stable"], s["reverse"])
    print(s["service"])
