"""R413. Join the sealed flow predictions to the Telecom record."""

from scripts import peer_flow as model
from scripts import peer_flow_score as scorer
from scripts import telecom_coverage_result as history

DOC = model.DOC.with_name("PEER_FLOW_RESULT.json")
DIGEST = "ea34b0294454b8d958974e48ed9de742b99ea247fabe0bfbe0685a3a476f5295"
h, need = model.h, model.need


def collect():
    p = model.verified()["pages"]
    labels = history.verified()
    s = scorer.score(p, labels["labels"], labels["crosses_day_start"])
    return {"sources": [model.DIGEST, history.DIGEST], "score": s}


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


if __name__ == "__main__":
    d = verified()["score"]
    for g in ("with_short", "without_short"):
        print(g, d[g]["all"]["methods"], d[g]["gate"])
    actual = history.verified()["labels"]
    for k, v in model.verified()["pages"].items():
        target = actual[k]["component"]
        x = v["rows"][target]
        print(
            k,
            target,
            v["all"],
            v["all"] == v["common"],
            x["neighbors"],
            x["other_support"],
            x["rank"]["peer"],
            x["drops"],
        )
