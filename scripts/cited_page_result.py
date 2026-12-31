"""R357. Retain every selection and alternative citation in the frozen comparisons."""

from scripts import cited_page as c
from scripts import cited_page_score as score

h, need, p = c.h, c.need, c.p
DOC = c.DOC.with_name("CITED_PAGE_RESULTS.json")
DIGEST = "b7b6c939b533776667f02b0c4bf0b49a6ccf406ed4d8f8444c253af096ca2bc6"


def collect(root):
    blocks = {"base": c.execute(root, "base")}
    first = c.read_choices(blocks["base"], "base", c.verified())
    if score.evaluate(first, c.TARGET)["proceed"]:
        blocks["test"] = c.execute(root, "test")
    else:
        need(not (root / c.FOLDER / "test").exists())
    return assemble(blocks)


def assemble(blocks):
    plan = c.verified()
    need(
        h.digest(blocks["base"])
        == "e0314b7afb3507d615627408a580a8b85639530f62d271c825c828d56e9165b1"
    )
    picks = c.read_choices(blocks["base"], "base", plan)
    first = score.evaluate(picks, c.TARGET)
    need(set(blocks) == ({"base", "test"} if first["proceed"] else {"base"}))
    if "test" in blocks:
        more = c.read_choices(blocks["test"], "test", plan)
        for k, v in picks.items():
            need(not v.keys() & more[k].keys())
            v.update(more[k])
    grades = score.evaluate(picks, c.TARGET)
    refs = {k: {} for k in picks}
    for stage, block in blocks.items():
        for (k, code), value in p.intake.feedback.marks(block["part"]):
            need(code not in refs[k] and code[0] in c.ARMS[stage])
            refs[k][code] = value["refs"] if value is not None else None
    return {
        "plan": c.DIGEST,
        "blocks": blocks,
        "costs": {k: c.previous.r.old.usage.cost(v) for k, v in blocks.items()},
        "refs": refs,
        "scores": grades,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(assemble(data["blocks"])))
    return data


if __name__ == "__main__":
    data = verified()
    print(data["costs"])
    for k, v in data["scores"]["cases"].items():
        print(
            k,
            {
                a: (x["hit"], x["exact"], x["empty"], x["extras"])
                for a, x in v["arms"].items()
            },
        )
    print("proceed", data["scores"]["proceed"], "advance", data["scores"]["advance"])
