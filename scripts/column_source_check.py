"""Re-examine projected fields against request paths independently of R348 answers."""

from collections import Counter

from scripts import column_origin as origin
from scripts import column_pages as cols

h, need, q = cols.h, cols.need, cols.q
DOC = cols.DOC.with_name("COLUMN_SOURCES.json")
DIGEST = "91c51805bbb0436470cb915e5cde09a3cc06b8136ce3f00e96564583a36f8de0"
FIELDS = ("name", "created", "copies", "rev", "limit")


def classify(items, query, rows):
    matched = Counter()
    present = Counter()
    for item, row in zip(items, rows, strict=True):
        parsed = q.fields(item, query)
        need((item.get("name") or item.get("rs")).rsplit("-", 1)[0] == row[1])
        need(all(parsed[k] == row[3][k] for k in ("rev", "basis", "copies", "limit")))
        need((parsed["created"] is None) == (row[3]["created"] is None))
        flags = origin.check(query, item, parsed)
        need(flags.keys() == set(FIELDS))
        for key in FIELDS:
            if key == "name" or parsed[key] is not None:
                present[key] += 1
                matched[key] += int(flags[key])
    return [[present[key], matched[key]] for key in FIELDS]


def check(raw, ref, plan):
    need(q.collect(raw) == ref)
    calls = [
        r
        for m in raw["messages"]
        if m["role"] == "assistant"
        for r in m.get("tool_calls") or []
    ]
    saved = {r["tool_call_id"]: r["result"] for r in raw["tool_calls"]}
    pages = []
    for page in plan["pages"]:
        i = page["issued"]
        req = calls[i - 1]
        entry = saved[req["id"]]
        params = q.base.tr._arguments(req)
        need(params["kind"] == "replicasets" and params["namespace"] == "boutique")
        query = params["jq_expr"]
        need(query == entry["params"]["jq_expr"])
        rows = [row for row in ref["rs"] if row[0][0] == i]
        objects = cols.source.objects(entry["data"])
        items = []
        for _, _, item in objects:
            if type(item) is not dict:
                continue
            name = q.RS.fullmatch(item.get("name") or item.get("rs") or "")
            if name and name[1] in q.SERVICES:
                items.append(item)
        need(
            len(items) == len(rows) == page["eligible"]
            and len(objects) - len(items) == page["other"]
        )
        pages.append([i, page["other"], classify(items, query, rows)])
    need(sum(p[2][0][0] for p in pages) == len(ref["rs"]))
    return pages


def collect():
    refs = q.verified()
    plan = cols.verified()
    cases = {}
    for _, items in q.priority.inputs():
        for k, raw in items:
            need(k not in cases)
            cases[k] = check(raw, refs[k], plan[k])
    need(refs.keys() == plan.keys() == cases.keys())
    return {
        "input": q.DIGEST,
        "format": cols.DIGEST,
        "keys": list(FIELDS),
        "cases": dict(sorted(cases.items())),
    }


def counts(doc):
    results = {group: {key: [0, 0] for key in FIELDS} for group in ("early", "full")}
    refs = q.verified()
    plan = cols.verified()
    need(refs.keys() == doc["cases"].keys() == plan.keys())
    for k, items in doc["cases"].items():
        need(
            [(i, n) for i, n, _ in items]
            == [(p["issued"], p["other"]) for p in plan[k]["pages"]]
        )
        for i, n, counts in items:
            rows = [r for r in refs[k]["rs"] if r[0][0] == i]
            for key, (expected, verified) in zip(FIELDS, counts, strict=True):
                need(
                    0
                    <= verified
                    <= expected
                    == sum(key == "name" or r[3][key] is not None for r in rows)
                )
                for group in ("early", "full"):
                    if group == "early" and (
                        not rows or rows[0][0][1] > plan[k]["cut"]
                    ):
                        continue
                    results[group][key][0] += expected
                    results[group][key][1] += verified
    return results


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc["keys"] == list(FIELDS))
    need(doc["input"] == q.DIGEST and doc["format"] == cols.DIGEST)
    return counts(doc)


if __name__ == "__main__":
    print(verified())
