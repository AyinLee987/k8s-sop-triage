"""R347. Open the labels only after freezing each bounded projection."""

from scripts import column_pages as pages
from scripts import column_visibility as vis
from scripts import version_audit as prev

h, need = pages.h, pages.need
DOC = pages.DOC.with_name("COLUMN_AUDIT.json")
DIGEST = "5bbf3b76a648cdd33cde1e104817deb94600bd2c007b051a5d9de74ff58d58e9"


def totals(records):
    rows = [page for r in records.values() for page in r["pages"]]
    return {
        "pages": len(rows),
        "eligible": sum(p["eligible"] for p in rows),
        "other": sum(p["other"] for p in rows),
        "budget": sum(p["budget"] for p in rows),
        "actual": {
            mode: {
                "total": sum(p["chars"][mode] for p in rows),
                "max": max(p["chars"][mode] for p in rows),
                "clipped": sum(p["omitted"][mode] > 0 for p in rows),
                "exceeded": sum(p["chars"][mode] > p["budget"] for p in rows),
            }
            for mode in pages.VARIANTS
        },
    }


def audit():
    old = prev.verified()["result"]
    labels = prev.cpu.first.verified()
    records = pages.verified()
    budget = totals(records)
    need(not any(x["exceeded"] for x in budget["actual"].values()))
    target = prev.cpu.cpu(records, labels)
    result = vis.evaluate(pages.q.verified(), records, target, labels["initial"])
    for phase in ("early", "full"):
        now = result[phase]
        was = old[phase]
        for group in ("all", "target", "other", "omitted", "selected"):
            need(now[group]["n"] == was[group]["n"])
            for left, right in (
                ("A", "excerpt"),
                ("B", "shared"),
                ("original", "original"),
            ):
                need(now[group]["paired"][left] == was[group][right])
        for k, row in was["details"].items():
            for s, rec in row["services"].items():
                item = now["details"][k]["services"][s]
                need(
                    item["paired"]["A"] == rec["excerpt"]
                    and item["paired"]["B"] == rec["shared"]
                )
    return {
        "source": pages.DIGEST,
        "previous": prev.DIGEST,
        "budget": budget,
        "result": result,
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == audit())
    return obj


if __name__ == "__main__":
    obj = verified()
    print(obj["budget"])
    result = obj["result"]
    for phase in ("early", "full"):
        now = result[phase]
        print(phase, now["rows"])
        for g in ("all", "target", "other", "omitted"):
            x = now[g]
            print(g, x["n"], x["drop"], x["paired"], x["lost"], x["mismatch"]["D"])
    print(result["recovered"], result["recovered_questions"], result["advance"])
