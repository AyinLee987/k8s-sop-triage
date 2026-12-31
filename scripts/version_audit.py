"""R346. Open labels and compare direct name joins across the two handoff cuts."""

from collections import Counter

from scripts import counter_audit as cpu
from scripts import quota_signal as baseline
from scripts import version_pages as pages
from scripts import version_visibility as vis

need, h = pages.need, pages.h
DOC = pages.DOC.with_name("VERSION_AUDIT.json")
DIGEST = "921b549ff347f407e464b45a7b97caa120b7513be4840d44b4f375d9a74e051c"


def audit():
    records = pages.verified()
    data = pages.q.verified()
    labels = cpu.first.verified()
    target = cpu.cpu(records, labels)
    counts = cpu.verified()["result"]
    for k, ref in cpu.pages.verified().items():
        expected = Counter(
            (p["issued"], row[0], row[1], row[2], row[4])
            for p in ref["pages"]
            for row in p["rows"]
        )
        observed = Counter(
            (r[0][0], r[1], r[3], r[4], flag[1] is not None)
            for r, flag in zip(data[k]["readings"], records[k]["readings"], strict=True)
        )
        need(expected == observed and ref["cut"] == records[k]["cut"])
    result = vis.evaluate(data, records, target, labels["initial"])
    for phase in ("early", "full"):
        part = result[phase]
        other = counts[phase]
        need(part["target"]["n"] == other["target"]["n"])
        need(part["omitted"]["n"] == other["omitted"]["n"])
    # R324 used the first qualifying batch. Here we aggregate every batch up to each cut.
    first = {
        k: item["choices"]["paired"]["selected"]
        for k, item in baseline.verified().items()
        if item["choices"]["paired"]
    }
    last = {
        k: [s for s, u in v["services"].items() if u["original"]]
        for k, v in result["full"]["details"].items()
        if any(u["original"] for u in v["services"].values())
    }
    return {
        "pages": pages.DIGEST,
        "initial": cpu.first.DIGEST,
        "counters": cpu.DIGEST,
        "baseline": baseline.DIGEST,
        "first_joins": first,
        "last_joins": last,
        "result": result,
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == audit())
    return obj


if __name__ == "__main__":
    result = verified()["result"]
    for phase in ("early", "full"):
        row = result[phase]
        print(phase, row["rows"])
        for group in ("all", "target", "omitted", "other"):
            counts = row[group]
            print(
                group,
                {k: v for k, v in counts.items() if k != "reasons"},
                counts["reasons"]["excerpt"],
            )
    print(result["recovered"], result["recovered_questions"], result["advance"])
