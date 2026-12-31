"""R443. Attach names that really occur inside the cited denial; keep each original pick."""

import re
from collections import defaultdict

from scripts import unprompted_score as prev

h, need = prev.h, prev.need
DOC = prev.DOC.with_name("EXCLUSION_NAMES.json")
DIGEST = "bb9f07f464ed4f11ab0ce6c1940343f684678284e4b86602ab121059989fbf07"
SERVICES = prev.u.q.SERVICES
METHODS = ("original", "two", "literal", "full", "list", "common")


def aliases(names):
    groups = defaultdict(set)
    for name in names:
        for term in (name, name.removesuffix("service")):
            if term:
                groups[term].add(name)
    return {k: next(iter(v)) for k, v in groups.items() if len(v) == 1}


def mentions(text, start=0):
    terms = aliases(SERVICES)
    tokens = re.finditer(
        r"(?<![\w-])[a-z0-9-]+(?![\w-])", text, re.IGNORECASE | re.ASCII
    )
    out = []
    for m in tokens:
        word = m[0].lower()
        if word in terms:
            out.append(
                [terms[word], m.start() + start, m.end() + start, word == terms[word]]
            )
    return out


def extracts(data):
    answers = prev.u.q.holmes()
    papers = {}
    for s, _ in data["jobs"].values():
        if s not in papers:
            text = prev.u.q.mask(answers[s][0])
            papers[s] = (text, prev.a.names.project(text)["rows"])
    tokens = {}
    for j, (s, _) in data["jobs"].items():
        text, items = papers[s]
        rows = []
        for mark in data["rows"][j]["marks"]:
            loc = mark["location"]
            mw = []
            owner = []
            if isinstance(loc, list):
                begin, end, sha = loc
                quote = text[begin:end]
                need(h.digest(quote) == sha)
                mw = mentions(quote, begin)
                owner = list(
                    dict.fromkeys(
                        n
                        for r in items
                        if prev.intersects(r["span"], loc)
                        for n in r["A"]
                    )
                )
            rows.append({"mentions": mw, "owners": owner})
        tokens[j] = rows
    return tokens


def build(data, tokens):
    """No acceptance target or manual annotations enter the proposals."""
    lines = []
    for j, (s, rep) in data["jobs"].items():
        marks = data["rows"][j]["marks"]
        for rank, (row, e) in enumerate(zip(marks, tokens[j], strict=True), 1):
            loc = row["location"]
            original = row["service"]
            need(original in SERVICES)
            start = 0
            for n, a, b, whole in e["mentions"]:
                need(n in SERVICES and type(whole) is bool and type(loc) is list)
                need(
                    max(start, loc[0]) <= a < b <= loc[1]
                    and b - a == len(n if whole else n.removesuffix("service"))
                )
                start = b
            need(all(n in SERVICES for n in e["owners"]))
            lines.append(
                {
                    "job": j,
                    "paper": s,
                    "read": rep,
                    "rank": rank,
                    "loc": loc,
                    "pick": original,
                    **e,
                }
            )
    for row in lines:
        orig = row["pick"]
        names = list(dict.fromkeys(n for n, *_ in row["mentions"] if n != orig))
        full = list(
            dict.fromkeys(
                n for n, _, _, canonical in row["mentions"] if canonical and n != orig
            )
        )
        common = {
            n
            for p in lines
            if p["paper"] == row["paper"]
            and p["read"] != row["read"]
            and prev.intersects(row["loc"], p["loc"])
            for n, *_ in p["mentions"]
        }
        row["options"] = {
            "original": [orig],
            "two": [orig, *names[:2]],
            "literal": [orig, *names],
            "full": [orig, *full],
            "list": list(dict.fromkeys([orig, *row["owners"]])),
            "common": [orig, *[n for n in names if n in common]],
        }
    return lines


def matches(row, service, passage, method):
    if (
        not prev.intersects(row["loc"], passage)
        or service not in row["options"][method]
    ):
        return False
    if row["pick"] == service:
        return True
    return any(
        n == service
        and passage[0] <= a < b <= passage[1]
        and (whole or method != "full")
        for n, a, b, whole in row["mentions"]
    )


def workload(rows, method):
    named = {(r["paper"], n) for r in rows for n in r["options"][method]}
    spans = {(r["paper"], *r["loc"][:2]) for r in rows if type(r["loc"]) is list}
    direct = {(r["paper"], r["pick"]) for r in rows}
    return {
        "rows": len(rows),
        "spans": len(spans),
        "pairs": len(named),
        "added": len(named - direct),
        "items": sum(len(r["options"][method]) for r in rows),
        "removed": len(direct - named),
    }


def calculate(data, tokens):
    rows = build(data, tokens)
    old = h.get(prev.a.DOC)
    need(h.digest(old) == prev.a.DIGEST)
    prev.review.verify(old)
    targets = {s: n for s, n, reason, *_ in prev.review.REVIEW if reason == "object"}
    references = {s: prev.references(old, s, n)[0] for s, n in targets.items()}
    by_report = {
        s: [r for r in rows if r["paper"] == s]
        for s in sorted({r["paper"] for r in rows})
    }
    by_read = {j: [r for r in rows if r["job"] == j] for j in data["jobs"]}
    reviewed = {}
    for s, n, reason, *_ in prev.review.REVIEW:
        if s in by_report and reason != "object":
            reviewed[s] = [n, reason]
    ceiling = [
        j
        for j, (s, _) in data["jobs"].items()
        if s in targets
        and any(prev.intersects(r["loc"], references[s]) for r in by_read[j])
    ]
    scores = {}
    for m in METHODS:
        hits = {}
        for j, (s, _) in data["jobs"].items():
            if s in targets:
                hits[j] = [
                    r["rank"]
                    for r in by_read[j]
                    if matches(r, targets[s], references[s], m)
                ]
        scores[m] = {
            "hits": hits,
            "total": sum(bool(x) for x in hits.values()),
            "union": workload(rows, m),
            "papers": {s: workload(group, m) for s, group in by_report.items()},
            "reads": {j: workload(group, m) for j, group in by_read.items()},
            "other_candidates": {
                s: [
                    [r["read"], r["rank"]] for r in by_report[s] if n in r["options"][m]
                ]
                for s, (n, _) in reviewed.items()
            },
        }
    first = scores["original"]
    need(first["union"]["pairs"] == data["summary"]["effort"]["proposed"]["services"])
    need(
        first["hits"]
        == {j: x["passage"] for j, x in data["summary"]["matches"].items()}
    )
    two = scores["two"]
    keep = (
        two["total"] == 4
        and two["union"]["pairs"] <= 2 * first["union"]["pairs"]
        and not two["union"]["removed"]
    )
    return {"ceiling": ceiling, "reviewed": reviewed, "scores": scores, "keep": keep}


def collect():
    data = prev.check()
    tokens = extracts(data)
    return {
        "source": prev.DIGEST,
        "reference": prev.a.DIGEST,
        "tokens": tokens,
        "result": calculate(data, tokens),
    }


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["source"] == prev.DIGEST
        and doc["reference"] == prev.a.DIGEST
    )
    need(doc["result"] == calculate(prev.check(), doc["tokens"]))
    return doc


if __name__ == "__main__":
    result = verified()["result"]
    for k, v in result["scores"].items():
        print(k, v["total"], h.encode(v["union"]))
