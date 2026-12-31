"""R403. Join the 60-second choices and actual injection services after sealing."""

from scripts import handoff_first_run as run
from scripts import handoff_first_score as scorer
from scripts import source_disagreement_result as previous

need, h = run.need, run.h
DOC = run.DOC.with_name("HANDOFF_FIRST_RESULT.json")
DIGEST = "677e2f1908a876b3d1d3a022eafb5536809fc657ef95bd4837bc3e97b012e50b"


def collect():
    choices, usage = run.verified()
    labels = previous.verified()["labels"]
    ranking = run.t.windows.t.verified()
    report = scorer.score(choices, labels, ranking)
    need(report["valid"] == usage["valid"])
    return {
        "sources": [run.DIGEST, previous.DIGEST, run.t.windows.t.DIGEST],
        "usage": usage,
        "score": report,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


if __name__ == "__main__":
    result = verified()
    print(result["usage"])
    for k in ("all", "send", "hold", "advance", "send_eligible"):
        print(k, result["score"][k])
