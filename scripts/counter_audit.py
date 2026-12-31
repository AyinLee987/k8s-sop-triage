"""R345. Link the frozen page projection to the CPU targets and early handoff."""

from collections import Counter

from scripts import counter_pages as pages
from scripts import counter_visibility as vis
from scripts import relay_checkpoint as first

h, need = pages.h, pages.need
DOC = pages.DOC.with_name("COUNTER_AUDIT.json")
DIGEST = "a39f3692c4d505473ed365af9b0c0db4e654ae01707bbb3ad98069e642680ffd"


def cpu(records, stage):
    targets = {}
    for k in records:
        truth = first.source._truth(k.split("-")[0])
        need([o["object"]["name"] for o in truth] == stage["truth"][k])
        names = [o["object"]["name"] for o in truth if o["mechanism"] == "cpu"]
        need(len(names) <= 1)
        targets[k] = names[0] if names else None
    return targets


def totals(reports):
    tables = [page for rec in reports.values() for page in rec["pages"]]
    rows = [row for page in tables for row in page["rows"]]
    mismatch = [
        [name, p["issued"], p["window"], p["reported"]]
        for name, rec in reports.items()
        for p in rec["pages"]
        if p["window"] != p["reported"]
    ]
    return {
        "pages": len(tables),
        "trimmed": sum(p["trimmed"] for p in tables),
        "rows": len(rows),
        "zero": sum(x[1] == 0 for x in rows),
        "absent": sum(x[1] is None for x in rows),
        "positive": sum(bool(x[1]) for x in rows),
        "removed_by_mask": sum(not x[3] for x in rows),
        "times": mismatch,
        "modes": {
            a: {
                "length": sum(p["size"][a] for p in tables),
                "kept": sum(x[i] for x in rows),
                "positive": sum(bool(x[1]) and x[i] for x in rows),
                "incomplete": sum(p["incomplete_full_rows"][a] for p in tables),
            }
            for i, a in enumerate(vis.ARMS, 4)
        },
    }


def audit():
    records = pages.verified()
    stage = first.verified()
    targets = cpu(records, stage)
    result = vis.evaluate(records, targets, stage["initial"])
    double = [
        k for k, v in stage["truth"].items() if len(v) > 1 and targets[k] is not None
    ]
    joint = Counter()
    for k in double:
        r = result["details"][k]
        joint[r["early"]["state"] + "_" + r["initial"]] += 1
    return {
        "pages": pages.DIGEST,
        "first": first.DIGEST,
        "totals": totals(records),
        "cpu_among_multiple": dict(sorted(joint.items())),
        "result": result,
    }


def verified():
    item = h.get(DOC)
    need(h.digest(item) == DIGEST and h.encode(item) == h.encode(audit()))
    return item


if __name__ == "__main__":
    x = verified()
    print(x["totals"], x["cpu_among_multiple"])
    result = x["result"]
    for phase in ("early", "full"):
        a = result[phase]
        print(phase, a["pages"], a["states"])
        for name in ("target", "other", "selected", "omitted"):
            z = a[name]
            print(
                name,
                z["n"],
                z["positive"],
                [z[m]["visible"] for m in vis.ARMS],
                z["page_positive"],
                [z[m]["page_visible"] for m in vis.ARMS],
            )
    print(result["recovered"], result["recovered_questions"], result["advance"])
