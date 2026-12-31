"""Summarize R420 without opening raw trace identifiers or incident labels."""

from scripts import query_joint as j
from scripts import query_joint_score as score

h, need = j.h, j.need
DOC = j.DOC.with_name("QUERY_JOINT_RESULT.json")
DIGEST = "fa4d3d6499d61f526e9f3b1a1f55b848b17c692b35d83739efbdf5492d95439b"


def collect():
    data = j.verified()
    need(data["repeats"] == score.REPEATS)
    return {"source": j.DIGEST, **score.summarize(data["cases"])}


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


if __name__ == "__main__":
    verdict = verified()
    print(verdict["advance"], verdict["eligible"])
    for k, pair in j.verified()["cases"].items():
        row = verdict["cases"][k]
        x, y = (w["traces"] for w in pair)
        sh = pair[1]["shuffle"]
        print(
            k,
            x["n"],
            x["both"],
            x["outer"],
            y["n"],
            y["both"],
            y["outer"],
            row["p95"],
            sh["changed"],
            sh["exchangeable"],
            sh["blocks"],
        )
