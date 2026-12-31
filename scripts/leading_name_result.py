"""R409. Determine whether the predeclared independent second pass is warranted."""

from scripts import leading_name_run as run
from scripts import leading_name_score as scorer

h, need, t = run.h, run.need, run.t
first = t.old.old.traces.first
DOC = t.DOC.with_name("LEADING_NAME_RESULT.json")
DIGEST = "07a886e95f61719d5fa5c47a39661b92a7930dcee29b30c04c56e2ea3d5fe170"


def report(one, usage, two=None):
    choices = first.run.verified()[0]
    truth = first.verified()["labels"]
    s = scorer.score(choices, truth, one, two)
    need(usage["total"] == 4 * len(one))
    need(
        usage["valid"]
        == usage["total"] - sum(len(s["missing"][a + "1"]) for a in t.ARMS)
    )
    return {
        "sources": [first.run.DIGEST, first.DIGEST, run.DIGEST],
        "usage": usage,
        "score": s,
    }


def collect():
    return report(*run.verified())


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


if __name__ == "__main__":
    d = verified()
    print(d["usage"])
    print(d["score"]["gate"])
    print(d["score"]["main"])
