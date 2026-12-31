"""R344. Compare paired final service sets while keeping missing votes separate."""

from scripts import relay_checkpoint as check

h, need, s, score = check.h, check.need, check.s, check.score
DOC = s.DOC.with_name("RELAY_RESULTS.json")
DIGEST = "3bee7262228a7b963a01261e90b80c3807be6a4b798b9cefd5b29197fde1692b"


def overlap(shown, final, truth):
    """Track carryover per cited name. A withheld list is only a scoring reference."""
    out = {}
    for category in ("extra", "true"):
        targets = [
            (k, v)
            for k in sorted(shown)
            for v in (shown[k] or [])
            if (v in truth[k]) == (category == "true")
        ]
        part = {"named": len(targets)}
        for a in score.ARMS:
            status = {
                "twice": [],
                "once": [],
                "neither": [],
                "invalid": [],
                "undecided": [],
            }
            for k, v in targets:
                rows = [final[k][a + i] for i in "12"]
                if None in rows:
                    name = "invalid"
                else:
                    count = sum(v in row for row in rows)
                    name = ("neither", "once", "twice")[count]
                    if not count and not all(rows):
                        name = "undecided"
                status[name].append([k, v])
            part[a] = status
        out[category] = part
    return out


def unpack(block, doc, plan):
    return s.values(block, plan["last"], doc["seal"], plan["pages"], "full")


def assemble(block, doc, plan):
    final = unpack(block, doc, plan)
    truth = doc["truth"]
    comparison = score.evaluate(doc["initial"], final, truth)
    need(comparison["early"] == doc["early"] and comparison["early"]["advance"])
    return {
        "checkpoint": check.DIGEST,
        "last": block,
        "usage": check.cost.cost(block),
        "comparison": comparison,
        "presence": {m: overlap(doc[m], final, truth) for m in ("initial", "sham")},
    }


def recover(root):
    doc = check.verified()
    return assemble(check.last(root), doc, s.verified())


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and check.DIGEST is not None)
    need(
        h.encode(obj) == h.encode(assemble(obj["last"], check.verified(), s.verified()))
    )
    return obj


if __name__ == "__main__":
    obj = verified()
    x = obj["comparison"]
    print(obj["usage"], x["advance"])
    for k, v in {**x["runs"], **x["arms"]}.items():
        print(k, {j: a for j, a in v.items() if type(a) is int})
    print(x["vs"], x["slices"])
