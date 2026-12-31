"""R358. Rebuild the plan-locked comparison, preserving abstentions and index-only choices."""

from scripts import log_index as s
from scripts import log_index_score as score
from scripts import rpc_result

h, need = s.h, s.need
DOC = s.DOC.with_name("LOG_INDEX_RESULTS.json")
DIGEST = "3c21a9e57ee7397ca85aff1f1737fcb365894aa80e1b389041895dcff7800d33"


def assemble(blocks):
    plan = s.verified()
    votes = s.refs_from(blocks["base"], "base", plan, s.CASE)
    proceed = score.evaluate(votes)["proceed"]
    need(set(blocks) == ({"base", "index"} if proceed else {"base"}))
    if proceed:
        votes.update(s.refs_from(blocks["index"], "index", plan, s.CASE))
    return {
        "plan": s.DIGEST,
        "blocks": blocks,
        "cost": {k: rpc_result.cost(v) for k, v in blocks.items()},
        "refs": votes,
        "scores": score.evaluate(votes),
    }


def collect(root):
    blocks = {"base": s.execute(root, "base")}
    votes = s.refs_from(blocks["base"], "base", s.verified(), s.CASE)
    if score.evaluate(votes)["proceed"]:
        blocks["index"] = s.execute(root, "index")
    else:
        need(not (root / s.FOLDER / "index").exists())
    return assemble(blocks)


def verified():
    report = h.get(DOC)
    need(DIGEST == h.digest(report) == h.digest(assemble(report["blocks"])))
    return report


if __name__ == "__main__":
    result = verified()
    print(result["cost"])
    for arm, row in result["scores"]["arms"].items():
        print(
            arm,
            {
                k: row[k]
                for k in ("exact", "empty", "invalid", "extra", "zero", "index_only")
            },
        )
    print({k: v for k, v in result["scores"].items() if k != "arms"})
