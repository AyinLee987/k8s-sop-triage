"""R292. An explicit, non-blind scope review of every keyed hit and B-screen lead.

These are case judgments on old reports, not a detector. Whole-object
exclusions say nothing about whether the author could infer the mechanism.
"""

from scripts import exclusion_scope_audit as a

need = a.need
# source, target, disposition, public turn, list item, first denial starts
REVIEW = (
    ("FL03-r1", "redis-cart", "command_only", 27, 9, ()),
    ("FL04-r2", "productcatalogservice", "retained_network", 19, None, (7102,)),
    ("FL04-r3", "productcatalogservice", "object", 18, 6, (6924,)),
    ("FL06-r3", "shippingservice", "pod_not_selector", 20, None, (8176,)),
    ("FL08-r1", "cartservice", "disputed_effect", 17, 1, (11380,)),
    ("FL08-r2", "cartservice", "disputed_effect", 26, 1, (4805, 5810)),
    ("FV07-r3", "emailservice", "object", 27, 6, (9422,)),
    ("H21", "emailservice", "after_receipt_only", None, 4, ()),
    ("H24", "emailservice", "service_mapping_only", None, 9, ()),
)


def leads(details):
    return {
        (s, t)
        for s, dd in details.items()
        for t, row in dd.items()
        if any(row["votes"]) or row["screen"]["B"]["rows"]
    }


def verify(data):
    details = data["summary"]["details"]
    need(leads(details) == {r[:2] for r in REVIEW})
    ids = {tuple(cell): j for j, cell in data["jobs"].items()}
    positive = {}
    for s, t, reason, step, n, starts in REVIEW:
        record = details[s][t]
        need(data["papers"][s]["turn"] == step)
        need(record["screen"]["B"]["rows"] == ([n] if n else []))
        paired = reason in ("object", "disputed_effect")
        state = "paired" if paired else "counter" if starts else "none"
        need(record["state"] == state)
        for rep in (1, 2):
            raw = data["readings"][ids[s, rep]]["marks"]
            group = [raw[v - 1] for v in record["votes"][rep - 1]]
            need(tuple(q[2][0] for q in group) == starts)
            if state == "counter":
                need(any(type(q[3]) is list for q in group))
        if reason == "object":
            need(record["shared"] and paired)
            label = data["labels"][s]
            (intervention,) = [
                r for r in a.q.v.grade._truth(label["case"]) if r["object"]["name"] == t
            ]
            need(
                intervention["type"] == "net_delay"
                and intervention["decidable"] is False
            )
            need(
                all(
                    grade["causes"] == [["对", "对"], ["错", "-"]]
                    for grade in label["original"]
                )
            )
            for rep in (1, 2):
                marks = data["readings"][ids[s, rep]]["marks"]
                need([marks[v - 1][1] for v in record["votes"][rep - 1]] == ["whole"])
            positive[label["case"]] = record["screen"]
    return positive


def check():
    data = a.check()
    positive = verify(data)
    return {
        "cases": sorted(positive),
        "screens": {
            k: {
                "matches": sum(bool(s[k]["rows"]) for s in positive.values()),
                "overlap": sum(bool(s[k]["overlap"]) for s in positive.values()),
            }
            for k in ("A", "B", "C")
        },
    }


if __name__ == "__main__":
    print(a.h.encode(check()))
