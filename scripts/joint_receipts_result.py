"""R359. Replay the joint catalog removal and verify citations against each visible subset."""

from scripts import joint_receipts as s
from scripts import joint_receipts_score as score
from scripts import rpc_result

h, need = s.h, s.need
DOC = s.DOC.with_name("JOINT_RECEIPTS.json")
DIGEST = "2e535e8f5c36f05f4983323c0c44a353f8f43aeb7610d5ae38374dd6ae6aece8"


def assemble(block):
    plan = s.verified()
    votes = s.base.refs_from(block, "all", plan, s.CASE)
    need(s.TARGET == score.TARGET and s.ARMS == score.ARMS)
    return {
        "plan": s.DIGEST,
        "block": block,
        "cost": rpc_result.cost(block),
        "refs": votes,
        "scores": score.evaluate(votes, bool(plan["remaining"])),
    }


def verified():
    report = h.get(DOC)
    need(h.digest(report) == DIGEST == h.digest(assemble(report["block"])))
    return report


if __name__ == "__main__":
    data = verified()
    print(data["cost"])
    for k, v in data["scores"]["arms"].items():
        print(k, v)
    print({k: v for k, v in data["scores"].items() if k != "arms"})
