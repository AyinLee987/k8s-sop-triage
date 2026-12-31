"""Replay the predeclared commitment rules using the pinned answer sources."""

from scripts import commitment_evidence as t
from scripts import commitment_score as scorer
from scripts import rpc_result as rpc
from scripts import ticket_transfer_result as rail

h, need = t.h, t.need
DOC = t.DOC.with_name("COMMITMENT_RESULT.json")
DIGEST = "a338ef2c7cd556e1eceb409a4093006bf8a3b9f9f91b0af5dd43a977f2be4912"


def references():
    labels = {
        **t.old.truth(),
        **rpc.references.verified()["new_labels"],
        **rail.verified()["labels"],
    }
    need(len(labels) == 132)
    return {k: v["service"] for k, v in labels.items()}


def collect():
    rows = t.verified()
    labels = references()
    report = scorer.score(rows, labels)
    return {
        "source": t.DIGEST,
        "labels": [t.old.old.DIGEST, rpc.references.DIGEST, rail.DIGEST],
        "result": report,
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj["result"]


if __name__ == "__main__":
    score = verified()
    for group in ("q", "u", "ob", "t"):
        section = score["groups"][group]
        print(
            group,
            section["send"],
            section["wrong"],
            section["methods"]["BL"]["alerts"],
            section["methods"]["BL"]["caught"],
        )
    print(score["gate"])
