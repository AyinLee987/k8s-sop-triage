"""R297. Compare service overlap, same exclusion row and matching passage separately."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from scripts import exclusion_decisions as review
from scripts import unprompted_exclusion as u

a, h, need = u.a, u.h, u.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "UNPROMPTED_EXCLUSION.json"
DIGEST = "2da332f234e68053d72e4de56ce1668002bf7b738c3979e0eeacb5a8e8d1abae"


def intersects(x, y):
    return type(x) is list and type(y) is list and max(x[0], y[0]) < min(x[1], y[1])


def workload(data, records):
    names = {s for s, _ in data["jobs"].values()}
    texts = [records["papers"][s]["list"] for s in names]
    rows = [r for t in texts for r in t["rows"] if r["C"]]
    summary = {
        "screen": {
            "rows": len(rows),
            "services": len(
                {
                    (s, k)
                    for s in names
                    for r in records["papers"][s]["list"]["rows"]
                    for k in r["C"]
                }
            ),
            "reports": sum(any(r["C"] for r in t["rows"]) for t in texts),
        }
    }
    for view in ("proposed", "both"):
        per = []
        seen = set()
        objects = set()
        hit = set()
        issued = unbound = unknown = 0
        for j, (s, rep) in data["jobs"].items():
            marks = data["rows"][j]["marks"]
            if marks is None:
                continue
            count = 0
            for r in marks:
                service = r["service"]
                if view == "both" and not u.in_c(records["papers"][s]["list"], service):
                    continue
                issued += 1
                count += 1
                hit.add(s)
                if service is None:
                    unknown += 1
                else:
                    objects.add((s, service))
                where = r["location"]
                if type(where) is list:
                    seen.add((s, *where[:2]))
                else:
                    unbound += 1
            per.append(count)
        summary[view] = {
            "reports": len(hit),
            "warnings": issued,
            "per_read": {str(n): c for n, c in sorted(Counter(per).items())},
            "spans": len(seen),
            "services": len(objects),
            "unbound": unbound,
            "unrecognized": unknown,
        }
    return summary


def references(d, s, service):
    detail = d["summary"]["details"][s][service]
    need(detail["state"] == "paired" and detail["shared"])
    paragraphs = []
    for j, (name, rep) in d["jobs"].items():
        if s != name:
            continue
        (vote,) = detail["votes"][rep - 1]
        k = d["readings"][j]["marks"][vote - 1]
        need(k[:2] == [service, "whole"])
        paragraphs.append(k[2])
    need(len(paragraphs) == 2 and paragraphs[0] == paragraphs[1])
    rows = d["papers"][s]["list"]["rows"]
    (idx,) = detail["screen"]["B"]["rows"]
    return paragraphs[0], rows[idx - 1]["span"]


def hits(marks, target, passage, item):
    if marks is None:
        return None
    record = {"named": [], "located": [], "passage": [], "item": []}
    for rank, row in enumerate(marks, 1):
        if row["service"] != target:
            continue
        record["named"].append(rank)
        anchor = row["location"]
        if type(anchor) is list:
            record["located"].append(rank)
            if intersects(anchor, passage):
                record["passage"].append(rank)
            if intersects(anchor, item):
                record["item"].append(rank)
    return record


def derive(data):
    old = h.get(a.DOC)
    need(h.digest(old) == a.DIGEST)
    review.verify(old)
    targets = {s: t for s, t, decision, *_ in review.REVIEW if decision == "object"}
    need(set(targets) == u.TARGETS)
    jobs = data["jobs"]
    need(jobs == u.roster(old) and jobs.keys() == data["rows"].keys())
    ref = {s: references(old, s, t) for s, t in targets.items()}
    matched = {}
    errors = Counter()
    for j, (s, rep) in jobs.items():
        row = data["rows"][j]
        markers = row["marks"]
        need(bool(row["issue"]) == (markers is None))
        if row["issue"]:
            errors[row["issue"]] += 1
        else:
            need(type(markers) is list and len(markers) <= 3)
            for r in markers:
                need(set(r) == {"service", "gap", "request", "location"})
                need(r["service"] is None or r["service"] in u.q.SERVICES)
                for k in ("gap", "request"):
                    need(re.fullmatch(r"[a-f0-9]{64}", r[k]))
                a.verify_span(r["location"], old["papers"][s]["length"])
        if s in targets:
            matched[j] = hits(markers, targets[s], *ref[s])
    blind = u.blind(data, old)
    return {
        "issues": dict(errors),
        "effort": workload(data, old),
        "matches": matched,
        "roster": blind,
    }


def recover(root):
    data, _ = u.collect(root)
    data["summary"] = derive(data)
    need(h.get(root / "unprompted297" / "blind.json") == u.anonymous(root))
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["summary"] == derive(data))
    return data


if __name__ == "__main__":
    print(h.encode(check()["summary"]))
