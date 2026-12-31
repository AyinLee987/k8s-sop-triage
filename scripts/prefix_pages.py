"""R350. Record mentions in later response bodies only. Do not load model judgments."""

from collections import defaultdict

from scripts import column_sessions as columns

relay = columns.intake
h, need, inp = relay.h, relay.need, relay.inp
DOC = columns.DOC.with_name("PREFIX_PAGES.json")
DIGEST = "8d3870ce3a9324a07d9cc25a3832c07a744226cefdac0ec8474c4f4dcd1416f8"


def scan(rows, cut, names):
    by_service = defaultdict(list)
    positions = set()
    pages = 0
    for item in rows:
        i, t = item["号"], item["批"]
        need(i not in positions and i > 0 and t > 0)
        positions.add(i)
        if (
            t <= cut
            or item["状态"] != "returned"
            or not any(p.strip() for p in item["回包"])
        ):
            continue
        pages += 1
        # Exclude arguments and ticket text. Never invent a name across a cut.
        for service in sorted(
            {s for part in item["回包"] for s in inp.trajectory.services(part)}
        ):
            need(service in names)
            by_service[service].append([i, t])
    return {"returned": pages, "mentions": dict(sorted(by_service.items()))}


def collect():
    plan = columns.verified()
    old = relay.verified()
    papers, meta = inp.collect()
    need(meta == old["pages"])
    texts = {}
    reports = {}
    for k, paper in papers.items():
        x = relay.prompt(paper, "early", None)
        need(h.digest(x) == plan["cases"][k]["digest"]["A"])
        reports[k] = scan(paper["full"], meta[k]["cut"], old["names"])
        need(
            reports[k]["returned"]
            == len(meta[k]["full"]["usable"]) - len(meta[k]["early"]["usable"])
        )
        texts[k] = x
    need(
        h.digest([old["first"], {j: texts[k] for j, (k, _) in old["first"].items()}])
        == old["seal"]["sign"]
    )
    return {
        "original": relay.DIGEST,
        "repeated": columns.DIGEST,
        "cases": dict(sorted(reports.items())),
    }


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["original"] == relay.DIGEST
        and doc["repeated"] == columns.DIGEST
    )
    meta = relay.verified()["pages"]
    need(doc["cases"].keys() == columns.verified()["cases"].keys() == meta.keys())
    out = {}
    for k, row in doc["cases"].items():
        n = meta[k]
        extra = set(n["full"]["usable"]) - set(n["early"]["usable"])
        need(len(extra) == row["returned"] and n["cut"] == 8)
        for s, items in row["mentions"].items():
            need(s in inp.NAMES and len({i for i, _ in items}) == len(items))
            need(all(i in extra and n["cut"] < t <= n["stop"] for i, t in items))
        out[k] = row["mentions"]
    return out
