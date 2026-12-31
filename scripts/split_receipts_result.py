"""R360. Report the split receipts and both fresh matched controls beside their original counts."""

from scripts import rpc_result
from scripts import split_receipts as s
from scripts import split_receipts_score as score

h, need = s.h, s.need
DOC = s.DOC.with_name("SPLIT_RECEIPTS.json")
DIGEST = "29ad9c4e3a283534a761523805529e5e26be84a40eb1fdce1912cac7f024ae58"


def assemble(block):
    votes = s.base.refs_from(block, "all", s.verified(), s.CASE)
    old = s.previous.verified()["scores"]["arms"]
    new = score.evaluate(votes)
    controls = {k: [old[k]["exact"], new["arms"][k]["exact"]] for k in "AN"}
    return {
        "plan": s.DIGEST,
        "block": block,
        "cost": rpc_result.cost(block),
        "refs": votes,
        "controls": controls,
        "scores": new,
    }


def verified():
    report = h.get(DOC)
    need(h.digest(report) == DIGEST == h.digest(assemble(report["block"])))
    return report


if __name__ == "__main__":
    data = verified()
    print(data["cost"], data["controls"])
    for k, v in data["scores"]["arms"].items():
        print(k, v)
    print({k: v for k, v in data["scores"].items() if k != "arms"})
