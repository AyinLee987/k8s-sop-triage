"""R350. Compare matched independent prefix judgments with the no-note final pair."""

from scripts import column_result as fresh
from scripts import prefix_pages as pages
from scripts import prefix_stability as scoring
from scripts import relay_result as late

h, need = pages.h, pages.need
DOC = pages.DOC.with_name("PREFIX_RESULTS.json")
DIGEST = "a20db1a2a726486dcfe4bcdad5284acbf7eb0b1f5d1b0e0b87943df16926c818"


def decisions():
    index = pages.verified()
    old = late.check.verified()
    new = fresh.verified()
    final = late.verified()
    early_plan = pages.relay.verified()
    fresh_plan = pages.columns.verified()
    a = pages.columns.values(new["block"], fresh_plan)
    b = late.unpack(final["last"], old, early_plan)
    for seal in (old["seal"], fresh_plan["seal"]):
        need(
            all(
                seal[key] == early_plan["seal"][key]
                for key in ("shape", "model", "effort")
            )
        )
    need(set(index) == set(a) == set(b) == set(old["initial"]) == set(old["truth"]))
    first = {k: [old["initial"][k], a[k]["A1"], a[k]["A2"]] for k in index}
    last = {k: [b[k]["A1"], b[k]["A2"]] for k in index}
    return first, last, old["truth"], early_plan["names"], index


def assemble():
    inputs = decisions()
    return {
        "index": pages.DIGEST,
        "first": late.check.DIGEST,
        "last": late.DIGEST,
        "repeat": fresh.DIGEST,
        "positions": h.digest(inputs[:2]),
        "analysis": scoring.evaluate(*inputs),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and h.encode(obj) == h.encode(assemble()))
    return obj


if __name__ == "__main__":
    a = verified()["analysis"]
    print(a["n"], a["empty"], a["invalid"], a["advance"])
    for phase in ("main", "sensitivity"):
        z = a[phase]
        print(phase, z["n"], z["disagreement"])
        for name, x in z["robust"].items():
            print(
                name,
                x["count"],
                x["denominator"],
                x["risk"],
                x["items"],
                x["locatable_questions"],
            )
